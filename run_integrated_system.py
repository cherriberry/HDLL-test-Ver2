import os
import sys
import argparse
import logging
import numpy as np
import json
from os.path import join
import math
import random

# Configure Logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s %(levelname)s %(message)s')
logger = logging.getLogger('integrated_system')

# Add paths for modules
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(os.path.join(BASE_DIR, 'utils'))
sys.path.append(os.path.join(BASE_DIR, 'defenses'))

# Import Utils
try:
    from fec_injector import FECInjector
    from transport_simulator import TransportSimulator
except ImportError as e:
    logger.error(f"Failed to import utils: {e}")
    sys.exit(1)

# Import Core Defenses
try:
    from front.front_core import FrontDefense
    from tamaraw.tamaraw_core import TamarawDefense
    from glue.glue_core import GlueDefense
    from wtfpad.wtfpad_core import WtfpadDefense
except ImportError as e:
    logger.error(f"Failed to import defense core modules: {e}")
    sys.exit(1)


def load_trace(fpath): 
    """Loads a trace file. Format: timestamp \t length (length > 0 outgoing, < 0 incoming)"""
    t = []
    try:
        with open(fpath,'r') as f:
            lines = f.readlines()
        for line in lines:
            parts = line.strip().split('\t')
            if len(parts) >= 2:
                # Handle potential float timestamp
                ts = float(parts[0])
                length = int(parts[1])
                t.append([ts, length])
    except Exception as e:
        logger.error(f"Error loading trace {fpath}: {e}")
        return []
    return t

def dump_trace(trace, output_path):
    """Dumps simulation result."""
    try:
        # Ensure directory exists
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        
        with open(output_path, 'w') as f:
            for pkt in trace:
                # Expected format from TransportSimulator: [time, length, metadata]
                # length is signed
                ts = pkt[0]
                length = int(pkt[1])
                meta = pkt[2] if len(pkt) > 2 else None
                
                # Output format: Time \t Length \t Metadata (JSON)
                if meta:
                    f.write(f"{ts:.6f}\t{length}\t{json.dumps(meta)}\n")
                else:
                    f.write(f"{ts:.6f}\t{length}\n")
    except Exception as e:
        logger.error(f"Error dumping trace {output_path}: {e}")

def run_system(trace_path, defense_name, defense_config, fec_strategy, net_config, output_dir):
    """
    Orchestrates the pipeline:
    Trace -> Defense (Padding) -> FEC Injection -> Network Simulation -> Result
    """
    fname = os.path.basename(trace_path)
    logger.info(f"--- Running {defense_name.upper()} + FEC {fec_strategy} on {fname} ---")

    # 1. Load Original Trace
    raw_trace = load_trace(trace_path)
    if not raw_trace:
        logger.error("Empty trace or load failed.")
        return

    # Convert to numpy array as expected by some defenses (e.g. Front uses slicing)
    raw_trace = np.array(raw_trace)

    # 2. Apply Defense (Padding)
    # The defense should return a schedule of packets (time, size) including dummies.
    logger.info("Step 1: Applying Defense Padding...")
    
    defense_instance = None
    if defense_name == 'front':
        defense_instance = FrontDefense(defense_config)
    elif defense_name == 'tamaraw':
        defense_instance = TamarawDefense(defense_config)
    elif defense_name == 'glue':
        defense_instance = GlueDefense(defense_config)
    elif defense_name == 'wtfpad':
        defense_instance = WtfpadDefense(defense_config)
    else:
        logger.error(f"Unknown defense type: {defense_name}")
        return

    # Call get_schedule or apply
    if hasattr(defense_instance, 'get_schedule'):
        padded_trace = defense_instance.get_schedule(raw_trace)
    else:
        padded_trace = defense_instance.apply(raw_trace)

    # 3. Apply FEC Injection
    # We must distinguish Real data (to be protected) from Dummy slots (to hold repair symbols).
    logger.info("Step 2: Injecting FEC...")
    
    # Initialize Injectors for both directions
    # Direction 1: Client -> Server (length > 0)
    # Direction -1: Server -> Client (length < 0)
    injector_client = FECInjector(fec_strategy, window_size=32, block_size=10) 
    injector_server = FECInjector(fec_strategy, window_size=32, block_size=10)
    
    # We prepare the trace for transport simulator
    # Format: [time, length, metadata]
    injected_trace = []
    
    # Counters for REAL content packets to assign IDs
    real_pkt_id_client = 0
    real_pkt_id_server = 0

    # Sort trace just in case defense didn't
    padded_trace.sort(key=lambda x: x[0])

    for pkt in padded_trace:
        ts = float(pkt[0])
        length = int(pkt[1])
        
        # Identify Dummy
        # Current logic: Check defense specific constants or metadata if present
        is_dummy = False
        drop_if_empty = False
        
        # Heuristic for identification
        if defense_name == 'front' and abs(length) == 888:
            is_dummy = True
        elif defense_name == 'tamaraw':
            # Check boolean flag from Tamaraw Core or dict
            if len(pkt) > 2:
                if pkt[2] is True:
                     is_dummy = True
                elif isinstance(pkt[2], dict) and (pkt[2].get('type') == 'dummy' or pkt[2].get('is_dummy')):
                     is_dummy = True
                
        elif defense_name == 'glue':
             # Glue appends noise.
             if len(pkt) > 2:
                  if isinstance(pkt[2], dict) and (pkt[2].get('type') == 'dummy' or pkt[2].get('is_dummy')):
                       is_dummy = True
                       drop_if_empty = pkt[2].get('drop_if_empty', False)

        elif defense_name == 'wtfpad':
             # wtfpad_core returns [time, length, is_dummy=True/False]
             if len(pkt) > 2 and pkt[2] is True:
                  is_dummy = True


        # Metadata holder
        meta = {}
        
        # Ensure direction specific injection
        direction = 1 if length > 0 else -1
        
        if is_dummy:
            # Try to start filling this dummy with FEC repair info
            if direction == 1:
                meta = injector_client.generate_dummy_content()
            else:
                meta = injector_server.generate_dummy_content()
            
            # If injector gives us nothing (no repair needed), it's just a normal dummy
            if not meta:
                if drop_if_empty:
                    continue # Skip emitting this packet
                meta = {'type': 'DUMMY', 'info': 'Padding'}
            else:
                # Mark as FEC carrying dummy
                pass # meta already set
                
        else:
            # It's a real packet carrying data
            if direction == 1:
                real_pkt_id_client += 1
                injector_client.process_real_packet(real_pkt_id_client)
            else:
                real_pkt_id_server += 1
                injector_server.process_real_packet(real_pkt_id_server)
                
        # Append to new trace
        # We keep original length (signed)
        injected_trace.append([ts, length, meta])

    # 4. Run Transport Simulation
    logger.info("Step 3: Simulating Network Transport...")
    
    # Ensure output dir exists for debug logs
    if not os.path.exists(output_dir):
        os.makedirs(output_dir)
        
    debug_log = join(output_dir, f"{fname}.debug.log")
    
    simulator = TransportSimulator(
        loss_rate=net_config.get('loss_rate', 0.0),
        rtt=net_config.get('rtt', 0.1),
        max_inflight=net_config.get('max_inflight', 20),
        seed=net_config.get('seed', 123),
        debug_log_path=debug_log,
        external_fec_rate=0.0 # We already applied FEC
    )

    # Use 'simulate' method of TransportSimulator
    # It expects list of [time, length, meta] (which we built)
    try:
        final_trace = simulator.simulate(injected_trace)
    except Exception as e:
        logger.error(f"Simulation failed: {e}")
        return

    # 5. Output Results
    out_path = join(output_dir, f"sim_{fname}")
    dump_trace(final_trace, out_path)
    
    # Calculate stats roughly
    total_pkt = len(final_trace)
    logger.info(f"Simulation complete. Output written to {out_path}. Total Packets: {total_pkt}")


def main():
    parser = argparse.ArgumentParser(description="Integrated FP System Runner")
    parser.add_argument('trace_path', help="Path to the cell trace file")
    
    # Defense Args
    parser.add_argument('--defense', choices=['front', 'tamaraw', 'glue', 'wtfpad'], required=True)
    
    # Config specific args
    parser.add_argument('--padl', type=int, default=50, help="Tamaraw Padding Length")
    parser.add_argument('--noise', choices=['True', 'False'], default='False', help="Glue Noise")
    
    # FEC Args
    parser.add_argument('--fec', choices=['A', 'B', 'C', 'D'], default='A', help="FEC Strategy") # Should match available strategies
    
    # Network Args
    parser.add_argument('--loss', type=float, default=0.0, help="Packet Loss Rate (0.0 - 1.0)")
    parser.add_argument('--rtt', type=float, default=0.1, help="RTT (seconds)")
    parser.add_argument('--seed', type=int, default=123, help="Random Seed")
    parser.add_argument('--out', default='results', help="Output Directory")

    args = parser.parse_args()

    # Prepare Config Dictionaries
    defense_config = {
        # Front defaults
        'client_min_dummy_pkt_num': 100, 
        'server_min_dummy_pkt_num': 100,
        
        # Tamaraw
        'padl': args.padl,
        
        # Glue
        'noise': args.noise,
        'traces_path': os.path.dirname(os.path.abspath(args.trace_path)) # Glue needs context sometimes
    }

    net_config = {
        'loss_rate': args.loss,
        'rtt': args.rtt,
        'seed': args.seed,
        'max_inflight': 20, # Static for now
        'external_fec_rate': 0.0
    }

    run_system(args.trace_path, args.defense, defense_config, args.fec, net_config, args.out)

if __name__ == "__main__":
    main()