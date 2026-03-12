import os
import subprocess
import sys
import shutil
import tempfile
import json

def run_test():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    data_dir = '/data/fuyuhan/AI-HDLL-Test/WebsiteFingerprinting/data/20000'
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

        def run_command(defense, fec, extra_args=[]):
            print(f"Testing {defense.upper()} with Strategy {fec}...")
            cmd = [
                "python", "run_integrated_system.py",
                temp_trace_path,
                "--defense", defense,
                "--fec", fec,
                "--out", output_dir_name
            ] + extra_args
            
            try:
                subprocess.check_call(cmd, cwd=base_dir)
                print(f"{defense.upper()} run successful.")
                return True
            except subprocess.CalledProcessError as e:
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
        defenses = ['front', 'tamaraw', 'glue']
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
