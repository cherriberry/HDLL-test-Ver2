import numpy as np
import logging
import random
import sys
import os

logger = logging.getLogger('front_core')

class FrontDefense:
    def __init__(self, config):
        self.config = config
        self.client_min_dummy_pkt_num = int(config.get('client_min_dummy_pkt_num', 100))
        self.server_min_dummy_pkt_num = int(config.get('server_min_dummy_pkt_num', 100))
        self.client_dummy_pkt_num = int(config.get('client_dummy_pkt_num', 300))
        self.server_dummy_pkt_num = int(config.get('server_dummy_pkt_num', 300))
        self.start_padding_time = int(config.get('start_padding_time', 0))
        self.max_wnd = float(config.get('max_wnd', 10))
        self.min_wnd = float(config.get('min_wnd', 10))
        
    def get_schedule(self, trace):
        """
        Returns a list of packets: [time, length, is_dummy]
        This represents the 'Noisy Trace' with dummy packets inserted.
        """
        # trace format: np.array([[time, length], ...])
        
        # Determine number of dummy packets to send
        if self.client_min_dummy_pkt_num != self.client_dummy_pkt_num:
            n_client_dummy = np.random.randint(self.client_min_dummy_pkt_num, self.client_dummy_pkt_num)
        else:
            n_client_dummy = self.client_dummy_pkt_num
            
        if self.server_min_dummy_pkt_num != self.server_dummy_pkt_num:
            n_server_dummy = np.random.randint(self.server_min_dummy_pkt_num, self.server_dummy_pkt_num)
        else:
            n_server_dummy = self.server_dummy_pkt_num

        # Determine windows for Rayleigh distribution
        client_wnd = np.random.uniform(self.min_wnd, self.max_wnd)
        server_wnd = np.random.uniform(self.min_wnd, self.max_wnd)

        # Basic trace info
        first_incoming_idx = np.where(trace[:,1] < 0)[0]
        first_incoming_time = trace[first_incoming_idx[0]][0] if len(first_incoming_idx) > 0 else 0
        last_pkt_time = trace[-1][0] if len(trace) > 0 else 0

        # Generate Timestamps
        client_timestamps = self._get_timestamps(client_wnd, n_client_dummy)
        # Filter: only keep those within trace duration
        client_timestamps = [t for t in client_timestamps if self.start_padding_time + t <= last_pkt_time]
        
        server_timestamps = self._get_timestamps(server_wnd, n_server_dummy)
        # Server dummies start after first incoming packet
        server_timestamps = [t + first_incoming_time for t in server_timestamps]
        server_timestamps = [t for t in server_timestamps if self.start_padding_time + t <= last_pkt_time]

        # Construct Packet List
        # Real packets: [time, length, is_dummy=False]
        packets = []
        for row in trace:
            packets.append([row[0], row[1], False])
            
        # Dummy packets: [time, length=888/-888, is_dummy=True]
        for t in client_timestamps:
            packets.append([t, 888, True])
            
        for t in server_timestamps:
            packets.append([t, -888, True])
            
        # Sort by timestamp
        packets.sort(key=lambda x: x[0])
        
        return packets

    def _get_timestamps(self, wnd, num):
        # Rayleigh distribution
        timestamps = sorted(np.random.rayleigh(wnd, num))
        return timestamps

    def generate_dummy_packet(self, direction, time):
        """
        Helper interface if needed by external caller for single packet generation.
        direction: 1 (Client), -1 (Server)
        """
        length = 888 if direction > 0 else -888
        return [time, length, True]
