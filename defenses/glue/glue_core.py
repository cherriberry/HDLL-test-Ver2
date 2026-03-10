import numpy as np
import logging
import random
import os
import glob
import pandas as pd

logger = logging.getLogger('glue_core')

class GlueDefense:
    def __init__(self, config):
        self.config = config
        self.noise = config.get('noise', False)
        if isinstance(self.noise, str):
            self.noise = (self.noise.lower() == 'true')
        self.waiting_time = float(config.get('waiting_time', 10.0))
        self.traces_path = config.get('traces_path', None)
        self.pending_dummy = None

    def on_real_packet(self, pkt):
        """
        pkt: [type, len, is_dummy]
        When a real packet is sent/processed, Glue schedules a dummy slot right after.
        """
        ts = pkt[0]
        # Glue logic: inject dummy after every real packet.
        # We assume pkt is real.
        self.pending_dummy = {
            'time': ts + 0.0001,
            'length': 0,
            'is_dummy': True
        }

    def decide_next_dummy(self, current_time, next_real_arrival_time=float('inf')):
        if self.pending_dummy:
             # Check if we can insert it before next real packet
             if self.pending_dummy['time'] <= next_real_arrival_time:
                  dummy = self.pending_dummy
                  self.pending_dummy = None
                  return dummy
             else:
                  # If next real packet is sooner, we might lose the chance?
                  # Or we just delay the dummy?
                  # Glue's design usually fits it in the gap.
                  # If gap is too small, maybe we skip? 
                  # For now, let's return it only if fit.
                  pass
        return None
    
    '''  
    def apply(self, trace):
        """
        trace: np.array([[time, length], ...])
        Returns: list of [time, length, is_dummy]
        """
        # Convert to list for processing
        # Original code modifies time relative to start
        
        # We start with the input trace as the base "merged" trace
        # In a real Glue scenario, we might merge multiple. Here we assume 1.
        
        # Normalize trace time to start at 0
        if len(trace) > 0:
            start_time = trace[0][0]
            trace[:, 0] -= start_time
        else:
            start_time = 0
            
        merged_trace = trace
        current_end_time = merged_trace[-1][0] if len(merged_trace) > 0 else 0
        
        if self.noise and self.traces_path:
            # Pick a noise trace
            noise_trace = self._get_noise_trace()
            if noise_trace is not None:
                # Calculate IAT
                iat = self._est_iat(merged_trace)
                delay = random.uniform(self.waiting_time, self.waiting_time + 5)
                
                # Merge noise
                # Noise starts at current_end + delay?
                # Original code: 
                # small_time = est_iat(trace)
                # load_trace(noise, max(t - small_time, 0))
                # merge(this, noise, start + small_time)
                
                # Simplified for this single-pass core:
                noise_start_time = current_end_time + 0.001 # Just append for now
                
                # Adjust noise time
                noise_trace[:, 0] -= noise_trace[0][0]
                noise_trace[:, 0] += noise_start_time
                
                # Helper to merge
                merged_trace = np.concatenate((merged_trace, noise_trace), axis=0)
        
        # Sort
        merged_trace = merged_trace[merged_trace[:, 0].argsort(kind='mergesort')]
        
        # Convert to list and interleave Dummy Slots for FEC
        final_trace = []
        for pkt in merged_trace:
            ts = float(pkt[0])
            length = int(pkt[1])
            
            # Real packet
            final_trace.append([ts, length, {'type': 'real'}])
            
            # Dummy Slot (Piggyback opportunity)
            # We add a small epsilon to time to ensure ordering after the real packet
            final_trace.append([ts + 0.000001, length, {'type': 'dummy', 'drop_if_empty': True}])
            
        return final_trace
        
        # So Glue *generates* FEC packets on the fly.
        # It doesn't have a pre-computed "Dummy Schedule" like Front.
        # It has a logic: "After every real packet, try to send a FEC packet".
        
        # How to model this in my unified `run_system.py`?
        # `run_system.py` iterates `noisy_trace` (Schedule).
        # If I return just the real packets, the loop in `run_system` needs to know:
        # "For this defense, should I inject a dummy now?"
        
        # Current `run_system` logic:
        # Iterate `noisy_trace`. If `is_dummy`, generate content.
        
        # To support Glue, `GlueDefense.apply` must return a list that *includes* the slots for the dummy/FEC packets.
        # So I will interleave Dummy slots into the schedule!
        
        result_schedule = []
        for pkt in merged_trace:
            ts = pkt[0]
            length = pkt[1]
            
            # The Real Packet (from original or noise)
            # Restore absolute time if needed (but we normalized to 0 relative to start, so add back original start)
            abs_ts = ts + start_time
            result_schedule.append([abs_ts, length, False])
            
            # The Potential FEC Slot
            # Glue tries to inject after every packet.
            # So we add a Dummy slot here.
            result_schedule.append([abs_ts + 0.0001, 0, True]) 
            # Length 0 or specific? Front used 888. I'll use 0 to indicate "Ask Injector".
            
        return result_schedule
    '''
    def _get_noise_trace(self):
        # Implementation depends on file system
        # Simplified: Return random packets
        return None 

    def _est_iat(self, trace):
        # ... logic ...
        return 0.1
