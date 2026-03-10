import sys
import os
import configparser
import logging
import numpy as np

# Adjust path to find sibling modules
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from adaptive import AdaptiveSimulator
from pparser import Packet, Trace, Flow, Packet
import constants as ct

logger = logging.getLogger('wtfpad_core')

class WtfpadDefense:
    def __init__(self, config):
        """
        config: A dictionary that might contain overrides. 
        But Wtfpad mainly relies on 'constants.conf'. 
        We will load 'constants.conf' here.
        """
        self.config = config
        
        # Load default configuration from constants.conf
        self.conf_parser = configparser.RawConfigParser()
        conf_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'constants.conf')
        if not os.path.exists(conf_path):
             logger.error(f"Config file not found: {conf_path}")
             self.wtf_config = {}
        else:
            self.conf_parser.read(conf_path)
            # Use 'default' section or Config override
            section = config.get('section', 'default')
            if section in self.conf_parser.sections():
                 self.wtf_config = dict(self.conf_parser[section])
            else:
                 self.wtf_config = dict(self.conf_parser['default'])

        # Explicitly disable FEC in AdaptiveSimulator by enforcing strategy 'A' (Baseline)
        self.wtf_config['fec_strategy'] = 'A'
        self.wtf_config['remove_tokens'] = 'True' # Default
        
        try:
            self.simulator = AdaptiveSimulator(self.wtf_config)
        except Exception as e:
            logger.error(f"Failed to initialize AdaptiveSimulator: {e}")
            self.simulator = None
            
        self.flows = {ct.IN: Flow(ct.IN), ct.OUT: Flow(ct.OUT)}
        self.pending_dummies = []
        self.last_packet = None
        self.gap_processed = False

    def on_real_packet(self, pkt):
        # Internal helper to set last packet
         # Convert to Packet object
        ts = pkt[0]
        length = pkt[1]
        direction = 1 if length > 0 else -1
        p = Packet(ts, direction, abs(length), dummy=False)
        self.last_packet = p
        
        # We start a new gap calculation
        self.gap_processed = False
        self.pending_dummies = [] 
        
        # update states
        flow = self.flows[direction]
        # simulator update_state modifies flow.state
        self.simulator.update_state(p, flow)

    def decide_next_dummy(self, current_time, next_real_arrival_time=float('inf')):
        if not self.simulator: return None
        if not self.last_packet: return None
             
        # Check pending dummies first
        if self.pending_dummies:
             # Sort
             self.pending_dummies.sort(key=lambda x: x['time'])
             d = self.pending_dummies[0]
             
             if d['time'] <= next_real_arrival_time:
                  # Confirm this dummy
                  self.pending_dummies.pop(0)
                  
                  # Update Internal State for Dummy
                  # This dummy acts as the 'last_packet' for subsequent padding in this gap?
                  # In AdaptiveSimulator logic, each emitted packet (real or dummy) triggers padding logic.
                  # "self.add_padding(i, trace, flow, ...)" is called FOR EACH packet.
                  # So yes, we treat dummy as a packet event.
                  
                  ts = d['time']
                  direction = d['direction'] # Use internal direction
                  d_pkt = Packet(ts, direction, abs(d['length']), dummy=True)
                  self.last_packet = d_pkt
                  self.gap_processed = False # Reset for new gap (dummy -> next_real)
                  
                  return d
             else:
                  # Dummy is scheduled AFTER next real.
                  # We wait for next real.
                  return None

        # If no pending, and gap not processed, generate possibilities
        if not self.gap_processed:
             self._generate_padding_options(next_real_arrival_time)
             self.gap_processed = True
             # Re-check pending
             return self.decide_next_dummy(current_time, next_real_arrival_time)
             
        return None

    def _generate_padding_options(self, next_real_time):
        # We use self.last_packet
        p = self.last_packet
        iat = next_real_time - p.timestamp
        if iat <= 0: return

        # Try 'snd' padding (same direction flow)
        flow = self.flows[p.direction]
        self._check_padding(p, flow, 'snd', iat)
        
        # Try 'rcv' padding (opposite direction flow)
        oppflow = self.flows[-p.direction]
        self._check_padding(p, oppflow, 'rcv', iat)

    def _check_padding(self, packet, flow, on, iat):
        # Sample timeout
        histogram = self.simulator.hist[flow.state][flow.direction][on]
        if histogram is None: return

        timeout = histogram.random_sample()

        if timeout < iat:
             # Generate dummy
             ts = packet.timestamp + timeout
             l = self.simulator.length_distrib.random_sample()
             
             # Direction logic:
             # on='snd' => Padding in flow direction
             # on='rcv' => Padding in OPPOSITE direction of flow? 
             # Wait, flow.direction IS the direction of the flow.
             # AdaptiveSimulator:
             # self.add_padding(i, trace, flow, 'snd') -> uses flow.direction
             # self.add_padding(i, trace, oppflow, 'rcv') -> uses oppflow.direction
             
             # So 'on' param just selects histogram key, but direction is always flow.direction
             d_dir = flow.direction
             
             dummy = {
                 'time': ts,
                 'length': int(l) * d_dir,
                 'is_dummy': True,
                 'direction': d_dir
             }
             
             self.pending_dummies.append(dummy)
             
             # Remove token
             # Correct logic: remove the sampled timeout from histogram
             histogram.remove_token(timeout)

    def get_schedule(self, trace):
        # Legacy support
        pass

