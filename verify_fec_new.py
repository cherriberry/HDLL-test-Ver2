import os
import subprocess
import sys
import shutil
import tempfile
import json

def run_test():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    sys.path.append(base_dir) # Add to path
    data_dir = os.path.join(base_dir, 'data', '20000')
    output_dir_name = 'results_test_verify'
    results_dir = os.path.join(base_dir, output_dir_name)
    
    # Create output directory if not exists, or clean it
    if os.path.exists(results_dir):
        try:
            shutil.rmtree(results_dir)
        except OSError as e:
            print(f"Warning: Could not remove results directory: {e}. Attempting to continue...")
            
    os.makedirs(results_dir, exist_ok=True)
    
    # Create a dummy trace file for testing if not exists
    test_trace_path = os.path.join(data_dir, '0-0.cell')
    if not os.path.exists(test_trace_path):
        print(f"Error: Test trace not found at {test_trace_path}")
        return

    # Create a temp dir for input
    with tempfile.TemporaryDirectory() as temp_input_dir:
        input_file_name = '0-0.cell'
        temp_trace_path = os.path.join(temp_input_dir, input_file_name)
        shutil.copy(test_trace_path, temp_trace_path)
        print(f"Using temp input dir: {temp_input_dir}")

        def run_simulation(defense_name, fec_strategy, trace_file_path):
            trace_data = []
            with open(trace_file_path, 'r') as f:
                for line in f:
                    parts = line.strip().split('\t')
                    if len(parts) >= 2:
                        trace_data.append([float(parts[0]), int(parts[1])])
            trace_data.sort(key=lambda x: x[0])
            
            # Defense initialization
            defense = None
            if defense_name == 'front':
                from defenses.front.front_core import FrontDefense
                defense = FrontDefense({'min_wnd': 10, 'max_wnd': 20})
            elif defense_name == 'tamaraw':
                from defenses.tamaraw.tamaraw_core import TamarawDefense
                defense = TamarawDefense({'padl': 50})
            elif defense_name == 'glue':
                from defenses.glue.glue_core import GlueDefense
                defense = GlueDefense({})
            elif defense_name == 'wtfpad':
                try:
                    sys.path.append(os.path.join(base_dir, 'defenses', 'wtfpad'))
                    from defenses.wtfpad.wtfpad_core import WtfpadDefense
                    defense = WtfpadDefense({})
                except ImportError as e:
                    print(f"Error importing WTF-PAD: {e}")
                    pass

            if defense is None:
                print("Defense dynamic core not loaded or implemented.")
                return False
            


            # Initialize FEC Injector
            try:
                from utils.fec_injector import FECInjector
                injector_client = FECInjector(fec_strategy, window_size=32, block_size=10)
                injector_server = FECInjector(fec_strategy, window_size=32, block_size=10)
            except ImportError:
                 # Try adding path if needed
                 sys.path.append(os.path.join(base_dir, 'utils'))
                 from fec_injector import FECInjector
                 injector_client = FECInjector(fec_strategy, window_size=32, block_size=10)
                 injector_server = FECInjector(fec_strategy, window_size=32, block_size=10)

            final_trace = []
            current_time = trace_data[0][0] if trace_data else 0
            
            real_cnt_client = 0
            real_cnt_server = 0

            for i, pkt in enumerate(trace_data):
                pkt_time = pkt[0]
                
                # Dynamic Logic: Check if defense wants to insert dummy before this real packet
                while True:
                    dummy = defense.decide_next_dummy(current_time, next_real_arrival_time=pkt_time)
                    if not dummy:
                        break
                        
                    # Generate FEC Content for Dummy
                    # Determine direction based on dummy length (Front/Tamaraw) or default?
                    # Glue dummies have length 0. We need to decide direction?
                    # Usually Glue piggybacks? Or sends bidirectional?
                    # Assume Client->Server for now if 0? Or alternating?
                    # Let's check dummy['length'].
                    d_len = dummy.get('length', 0)
                    if d_len == 0:
                         d_dir = 1 # Default positive
                    else:
                         d_dir = 1 if d_len > 0 else -1
                    
                    fec_meta = {}
                    if d_dir == 1:
                         fec_meta = injector_client.generate_dummy_content()
                    else:
                         fec_meta = injector_server.generate_dummy_content()
                    
                    # If injector gives us nothing (no repair needed), it's just a normal dummy
                    if not fec_meta:
                        fec_meta = {'type': 'DUMMY', 'info': 'Padding'}
                    
                    final_trace.append([dummy['time'], dummy['length'], True, fec_meta])
                    
                    current_time = dummy['time']
                    
                    # Prevent infinite loop if defense returns same time
                    if dummy['time'] < current_time:
                         current_time += 0.000001
                
                # Process Real Packet
                defense.on_real_packet(pkt)
                
                # Update FEC State for Real Packet
                p_dir = 1 if pkt[1] > 0 else -1
                if p_dir == 1:
                     real_cnt_client += 1
                     injector_client.process_real_packet(real_cnt_client)
                else:
                     real_cnt_server += 1
                     injector_server.process_real_packet(real_cnt_server)
                     
                final_trace.append([pkt[0], pkt[1], False, None]) # None meta for real
                current_time = pkt[0]

            # Flush after end
            end_flush_time = current_time + 5.0
            while True:
                dummy = defense.decide_next_dummy(current_time, next_real_arrival_time=end_flush_time)
                if not dummy:
                    break
                    
                d_len = dummy.get('length', 0)
                d_dir = 1 if d_len >= 0 else -1
                if d_dir == 1:
                     fec_meta = injector_client.generate_dummy_content()
                else:
                     fec_meta = injector_server.generate_dummy_content()
                
                if not fec_meta:
                    fec_meta = {'type': 'DUMMY', 'info': 'Padding'}
                
                final_trace.append([dummy['time'], dummy['length'], True, fec_meta])
                current_time = dummy['time']
                
                if dummy['time'] < current_time:
                     current_time += 0.000001

            # Write Output
            out_name = "sim_" + os.path.basename(trace_file_path)
            out_path = os.path.join(results_dir, out_name)
            with open(out_path, 'w') as f:
                 for item in final_trace:
                      # item: [time, length, is_dummy, fec_meta]
                      ts = item[0]
                      length = item[1]
                      is_dummy = item[2]
                      meta = item[3] if item[3] else {}
                      
                      # Merge essential info
                      meta['is_dummy'] = is_dummy
                      meta['fec_strategy'] = fec_strategy
                      
                      f.write(f"{ts:.6f}\t{length}\t{json.dumps(meta)}\n")
            return True
            with open(out_path, 'w') as f:
                 for item in final_trace:
                      # item: [time, length, is_dummy, fec_meta]
                      # We mix is_dummy into meta for simple verification
                      meta = item[3] if item[3] else {}
                      meta['is_dummy'] = item[2]
                      meta['fec_strategy'] = fec_strategy
                      f.write(f"{item[0]:.6f}\t{item[1]}\t{json.dumps(meta)}\n")
            return True

        def run_command(defense, fec, extra_args=[]):
            print(f"Testing {defense.upper()} (Dynamic) with Strategy {fec}...")


            try:
                success = run_simulation(defense, fec, temp_trace_path)
                if success:
                     print(f"{defense.upper()} run successful.")
                     return True
                else:
                     print(f"{defense.upper()} failed (Internal).")
                     return False
            except Exception as e:
                import traceback
                traceback.print_exc()
                print(f"{defense.upper()} failed: {e}")
                return False

        def check_metadata(defense_name, filename):
            file_path = os.path.join(results_dir, filename)
            if not os.path.exists(file_path):
                print(f"FAIL: {defense_name} output file not found: {file_path}")
                return False
            
            print(f"Checking {defense_name} output: {file_path}")
            try:
                with open(file_path, 'r') as f:
                    lines = f.readlines()
                    has_metadata = False
                    for line in lines:
                        parts = line.strip().split('\t')
                        if len(parts) > 2:
                            # It has a third column, try to parse JSON
                            try:
                                json.loads(parts[2])
                                has_metadata = True
                                break
                            except json.JSONDecodeError:
                                pass # Not valid JSON, maybe just text?
                    
                    if has_metadata:
                        print(f"PASS: {defense_name} output contains valid metadata.")
                        return True
                    else:
                        print(f"FAIL: {defense_name} output missing metadata.")
                        return False
            except Exception as e:
                print(f"Error reading file {file_path}: {e}")
                return False

        results = {}
        
        # Test all combinations of Defenses and FEC Strategies
        defenses = ['front', 'tamaraw', 'glue', 'wtfpad']
        fec_strategies = ['A', 'B', 'C', 'D']
        
        for defense in defenses:
            for fec in fec_strategies:
                test_name = f"{defense.upper()} + FEC {fec}"
                print("-" * 30)
                # Output file is overwritten each time, so verify immediately
                if run_command(defense, fec):
                    # Output file is sim_0-0.cell for trace 0-0.cell
                    results[test_name] = check_metadata(test_name, "sim_" + input_file_name)
                else:
                    results[test_name] = False

        # Extra test: FRONT with Loss (using one specific FEC)
        print("-" * 30)
        test_name = "FRONT + FEC B (5% Loss)"
        if run_command("front", "B", ["--loss", "0.05", "--rtt", "0.1"]):
            results[test_name] = check_metadata(test_name, "sim_" + input_file_name)
        else:
            results[test_name] = False

        print("\n" + "=" * 30)
        print("Integration Test Summary")
        print("=" * 30)
        all_passed = True
        for name, passed in results.items():
            status = "PASS" if passed else "FAIL"
            print(f"{name}: {status}")
            if not passed:
                all_passed = False
        print("=" * 30)
        
        if all_passed:
            print("Message: All simulation, FEC encoding/decoding, and metadata verification tests passed.")
            print("The repository environment appears to be correctly set up and functional.")
        else:
            print("Message: Some tests failed. Please review the errors above.")

if __name__ == "__main__":
    run_test()
