import os
import subprocess
import re
import csv
import sys
import time
import multiprocessing
import random

# Configuration
BASE_DIR = os.path.dirname(os.path.abspath(__file__))  # WebsiteFingerprinting/
DATA_DIR = os.path.join(BASE_DIR, "data", "20000_sample_100")
RESULTS_FILE = os.path.join(BASE_DIR, "comprehensive_results.csv")
LOG_DIR = os.path.join(BASE_DIR, "evaluation_logs")

# We now use run_integrated_system.py for cleaner architecture
# Need to adapt DEFENSES structure to match new script args
DEFENSES = [
    # Format: name, defense_type, specific_args (list)
    # run: python run_integrated_system.py trace --defense TYPE --fec STRATEGY --out OUT --loss L --rtt R ...
    {'name': 'front', 'type': 'front', 'args': []},
    {'name': 'tamaraw', 'type': 'tamaraw', 'args': []}, 
    {'name': 'glue', 'type': 'glue', 'args': []}
    # Note: WTF-PAD not supported yet in new system
]

STRATEGIES = ['A', 'B', 'C', 'D']
MAX_INFLIGHT_VALUES = [5, 20]
LOSS_RATES = [0.02, 0.05, 0.10, 0.20]

STATS_PATTERN = re.compile(
    r"\[TransportSimulator\] Stats: Total Real=(\d+), FEC=(\d+), Dummy=(\d+), Lost=(\d+), Recovered=(\d+), Retransmitted=(\d+), FCT=([\d\.]+), AvgLatency=([\d\.]+)"
)

def run_simulation(params):
    defense, strategy, inflight, loss_rate, trace_dir, seed = params
    
    # We iterate over all files in trace_dir manually since run_integrated_system works on single file
    files = [f for f in os.listdir(trace_dir) if f.endswith('.cell')]
    
    # Accumulate stats
    total_stats = {
        'total_real': 0, 'total_fec': 0, 'total_dummy': 0,
        'lost_real': 0, 'recovered_real': 0,
        'retransmitted_real': 0, 'fct': 0.0, 'latency': 0.0,
        'count': 0
    }
    
    for fname in files:
        trace_path = os.path.join(trace_dir, fname)
        out_dir = os.path.join(BASE_DIR, "results_comprehensive", f"{defense['name']}_{strategy}")
        
        cmd = [
            "python", "run_integrated_system.py",
            trace_path,
            "--defense", defense['type'],
            "--fec", strategy,
            "--loss", str(loss_rate),
            "--seed", str(seed),
            "--out", out_dir
        ]
        
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=60, cwd=BASE_DIR)
            output = res.stdout + res.stderr
            matches = STATS_PATTERN.findall(output)
            for m in matches:
                total_stats['total_real'] += int(m[0])
                total_stats['total_fec'] += int(m[1])
                total_stats['total_dummy'] += int(m[2])
                total_stats['lost_real'] += int(m[3])
                total_stats['recovered_real'] += int(m[4])
                total_stats['retransmitted_real'] += int(m[5])
                total_stats['fct'] += float(m[6])
                total_stats['latency'] += float(m[7])
                total_stats['count'] += 1
                
        except Exception as e:
            print(f"Error processing {fname}: {e}")
            
    count = total_stats['count']
    if count == 0: return None
    
    return {
        'Defense': defense['name'],
        'Strategy': strategy,
        'MaxInflight': inflight,
        'LossRate': loss_rate,
        'AvgRecovered': total_stats['recovered_real'] / count,
        'AvgRetransmitted': total_stats['retransmitted_real'] / count,
        'AvgFCT': total_stats['fct'] / count,
        'AvgLatency': total_stats['latency'] / count,
        'TotalFEC': total_stats['total_fec'],
        'TotalDummy': total_stats['total_dummy'],
        'Count': count
    }

def prepare_sample_data(source_dir, target_dir, sample_size=100):
    """
    Ensures that the target_dir exists and contains sample_size files from source_dir.
    """
    if os.path.exists(target_dir):
        # Check if it has enough files
        files = [f for f in os.listdir(target_dir) if f.endswith('.cell')]
        if len(files) >= sample_size:
            print(f"Sample directory {target_dir} already exists with {len(files)} files.")
            return

        print(f"Sample directory {target_dir} exists but has fewer than {sample_size} files. Re-sampling...")
        import shutil
        shutil.rmtree(target_dir)
    
    if not os.path.exists(source_dir):
        print(f"Error: Source directory {source_dir} does not exist. Cannot create sample.")
        sys.exit(1)

    print(f"Creating sample directory {target_dir} with {sample_size} files from {source_dir}...")
    os.makedirs(target_dir)
    
    all_files = [f for f in os.listdir(source_dir) if f.endswith('.cell')]
    if len(all_files) < sample_size:
        print(f"Warning: Source has only {len(all_files)} files, using all of them.")
        sample_files = all_files
    else:
        sample_files = random.sample(all_files, sample_size)
    
    import shutil
    for f in sample_files:
        shutil.copy(os.path.join(source_dir, f), os.path.join(target_dir, f))
    print("Sampling complete.")

def load_existing_results(filepath):
    existing_data = {}
    if os.path.exists(filepath):
        try:
            with open(filepath, 'r') as f:
                reader = csv.DictReader(f)
                for row in reader:
                    # Create a unique key for each task
                    # Key: (Defense, Strategy, MaxInflight, LossRate)
                    try:
                        key = (
                            row['Defense'],
                            row['Strategy'],
                            int(row['MaxInflight']),
                            float(row['LossRate'])
                        )
                        existing_data[key] = row
                    except (ValueError, KeyError):
                        continue # Skip malformed rows
            print(f"Loaded {len(existing_data)} existing results from {filepath}")
        except Exception as e:
            print(f"Warning: Could not read existing results: {e}")
    return existing_data

def main():
    if not os.path.exists(LOG_DIR):
        os.makedirs(LOG_DIR)
        
    # Ensure sample data exists
    SOURCE_DATA_DIR = os.path.join(BASE_DIR, "data", "20000")
    prepare_sample_data(SOURCE_DATA_DIR, DATA_DIR, 100)

    # Generate all combinations
    tasks = []
    seed = 12345 # Fixed seed for reproducibility across runs
    
    # We run on the whole directory, so trace_file argument is just a placeholder or the dir itself
    # But wait, if we run on the whole directory, we only need ONE task per configuration.
    
    print("Generating tasks for 6 defenses, 4 strategies, 2 inflight values, 4 loss rates...")
    
    for defense in DEFENSES:
        for strategy in STRATEGIES:
            for inflight in MAX_INFLIGHT_VALUES:
                for loss_rate in LOSS_RATES:
                    tasks.append((defense, strategy, inflight, loss_rate, DATA_DIR, seed))
    
    print(f"Total tasks: {len(tasks)}")
    
    # Run in parallel?
    # Be careful with parallelism as the scripts themselves might use multiprocessing (e.g. Glue, FRONT)
    # It's safer to run sequentially or with low parallelism if the scripts are single-threaded.
    # FRONT and Glue use multiprocessing. WTF-PAD and Tamaraw seem single-threaded or per-file.
    # To be safe and avoid OOM/CPU contention, let's run sequentially for now, or with very low pool size.
    # Given the user wants to run it, let's just run sequentially to be safe.
    
    results = []
    total = len(tasks)
    
    # Load existing results to skip completed tasks
    existing_results = load_existing_results(RESULTS_FILE)
    
    with open(RESULTS_FILE, 'w', newline='') as csvfile:
        fieldnames = ['Defense', 'Strategy', 'MaxInflight', 'LossRate', 'AvgRecovered', 'AvgRetransmitted', 'AvgFCT', 'AvgLatency', 'TotalFEC', 'TotalDummy', 'Count']
        writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
        writer.writeheader()
        
        for i, task in enumerate(tasks):
            defense_name = task[0]['name']
            strategy = task[1]
            inflight = task[2]
            loss_rate = task[3]
            
            print(f"Processing {i+1}/{total}: {defense_name} | {strategy} | Inf={inflight} | Loss={loss_rate}")
            
            # Check if result already exists
            key = (defense_name, strategy, inflight, loss_rate)
            if key in existing_results:
                print("  -> Skipping... found existing results")
                writer.writerow(existing_results[key])
                csvfile.flush()
                results.append(existing_results[key])
                continue

            res = run_simulation(task)
            if res:
                writer.writerow(res)
                csvfile.flush() # Ensure data is written
                results.append(res)
            else:
                print("  -> Failed or No Data")

    print(f"Done. Results saved to {RESULTS_FILE}")

if __name__ == "__main__":
    main()
