import sys
import os
import configparser
import logging
import numpy as np

# Adjust path to find sibling modules
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from adaptive import AdaptiveSimulator
from pparser import Packet, Trace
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
        # This prevents the simulator from generating stateful FEC metadata that would 
        # conflict with run_integrated_system's own injection loop.
        self.wtf_config['fec_strategy'] = 'A'
        self.wtf_config['remove_tokens'] = 'True' # Default
        
        # Initialize Simulator
        # We re-initialize simulator for each trace in get_schedule? 
        # AdaptiveSimulator maintains 'hist' (Model) which is expensive to build.
        # But 'simulate' method resets 'flows' state.
        # So we can keep one simulator instance.
        try:
            self.simulator = AdaptiveSimulator(self.wtf_config)
        except Exception as e:
            logger.error(f"Failed to initialize AdaptiveSimulator: {e}")
            self.simulator = None

    def get_schedule(self, trace):
        """
        trace: List of [time, length] (signed length)
        Returns: List of [time, length, is_dummy]
        """
        if not self.simulator:
            logger.error("Simulator not initialized.")
            return []

        # 1. Convert to pparser.Trace
        pp_trace = Trace()
        for pkt in trace:
            ts = float(pkt[0])
            signed_len = int(pkt[1])
            direction = 1 if signed_len > 0 else -1
            length = abs(signed_len)
            
            p = Packet(ts, direction, length, dummy=False)
            pp_trace.append(p)

        # 2. Run Simulation
        # The simulate method modifies pp_trace in-place and returns it
        # It adds dummy packets.
        padded_pp_trace = self.simulator.simulate(pp_trace)
        
        # 3. Convert back to simple list
        result = []
        for p in padded_pp_trace:
            # Reconstruct signed length
            s_len = p.length * p.direction
            # Check is_dummy
            is_dummy = getattr(p, 'dummy', False)
            
            result.append([p.timestamp, s_len, is_dummy])
            
        return result
