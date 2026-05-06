import os
import subprocess 
import shutil
import tempfile
import re
import statistics
import random

NUM_RUNS = 20
CONFIGS = ['default']#, 't1'] # default=Low Overhead, t1=High Overhead
LOSS_RATES = [0.005, 0.01, 0.02, 0.05]
FEC_RATES = [0.1, 0.2, 0.3, 0.4] # We can also vary this if needed, but for now we keep it fixed in run_strategy args.
BASE_SEED = 424242

def run_strategy(strategy, input_dir, base_dir, log_file, seed, config, loss_rate):
    # Determine defense-specific args based on config
    # For simplicity, assume all use 'front' for comparison here
    # or pass defense type in config
    defense_type = "front" 
    
    cmd = [
        "python", "run_integrated_system.py",
        # run_integrated_system takes a SINGLE trace file, not a directory
        # We need to iterate over files in input_dir inside this script if we want multi-file
        # But here we copy the test trace to temp_input_dir.
        # Temp input dir contains "0-0.cell".
        os.path.join(input_dir, "0-0.cell"), 
        "--defense", defense_type,
        "--fec", strategy,
        "--loss", str(loss_rate),
        "--rtt", "0.1",
        "--seed", str(seed),
        "--out", os.path.join(base_dir, "results_compare") # Dump results somewhere
    ]
    try:
        # run_integrated_system.py prints logs to stderr/stdout
        # We need to capture it to parse
        output = subprocess.check_output(cmd, cwd=base_dir, stderr=subprocess.STDOUT).decode()
        return parse_stats(output)
    except subprocess.CalledProcessError as e:
        print(f"Strategy {strategy} failed: {e.output.decode()}")
        return None

def parse_stats(output):
    stats = {
        'total_real': 0,
        'total_fec': 0,
        'total_dummy': 0,
        'lost_real': 0,
        'total_lost': 0,
        'recovered_real': 0,
        'retransmitted_real': 0,
        'fct': 0.0,
        'avg_latency': 0.0,
        'unrecovered': 0,
        'residual_loss_rate': 0.0,
        'recovery_rate': 0.0,
        'recover_latency_p50': 0.0,
        'recover_latency_p95': 0.0,
        'recover_latency_p99': 0.0,
        'overhead_ratio': 0.0,
        'cost_per_recovered': 0.0,
        'goodput': 0.0,
        'recovery_efficiency': 0.0,
        'recovered_by_retrans': 0,
        'lost_but_delivered': 0
    }
    
    pattern = (
        r"\[TransportSimulator\] Stats: "
        r"Total Real=(\d+), FEC=(\d+), Dummy=(\d+), Lost=(\d+), Recovered=(\d+), Retransmitted=(\d+), "
        r"FCT=([\d\.]+), AvgLatency=([\d\.]+), Unrecovered=(\d+), ResidualLossRate=([\d\.]+), "
        r"RecoveryRate=([\d\.]+), RecoverLatencyP50=([\d\.]+), RecoverLatencyP95=([\d\.]+), RecoverLatencyP99=([\d\.]+), "
        r"OverheadRatio=([\d\.]+), CostPerRecovered=([\d\.]+), Goodput=([\d\.]+), RecoveryEfficiency=([\d\.]+), "
        r"RecoveredByRetrans=(\d+), LostButDelivered=(\d+)"
    )
    matches = re.findall(pattern, output)
    
    for match in matches:
        stats['total_real'] += int(match[0])
        stats['total_fec'] += int(match[1])
        stats['total_dummy'] += int(match[2])
        stats['lost_real'] += int(match[3])
        stats['recovered_real'] += int(match[4])
        stats['retransmitted_real'] += int(match[5])
        stats['fct'] = float(match[6])
        stats['avg_latency'] = float(match[7])
        stats['unrecovered'] += int(match[8])
        stats['residual_loss_rate'] += float(match[9])
        stats['recovery_rate'] += float(match[10])
        stats['recover_latency_p50'] += float(match[11])
        stats['recover_latency_p95'] += float(match[12])
        stats['recover_latency_p99'] += float(match[13])
        stats['overhead_ratio'] += float(match[14])
        stats['cost_per_recovered'] += float(match[15])
        stats['goodput'] += float(match[16])
        stats['recovery_efficiency'] += float(match[17])
        stats['recovered_by_retrans'] += int(match[18])
        stats['lost_but_delivered'] += int(match[19])

    # Backfill total_lost using equivalent relation in this model.
    stats['total_lost'] = stats['lost_real']

    if not matches:
        fallback_pattern = r"\[TransportSimulator\] Stats: Total Real=(\d+), FEC=(\d+), Dummy=(\d+), Lost=(\d+), Recovered=(\d+), Retransmitted=(\d+), FCT=([\d\.]+), AvgLatency=([\d\.]+)"
        fallback_matches = re.findall(fallback_pattern, output)
        for match in fallback_matches:
            stats['total_real'] += int(match[0])
            stats['total_fec'] += int(match[1])
            stats['total_dummy'] += int(match[2])
            stats['lost_real'] += int(match[3])
            stats['recovered_real'] += int(match[4])
            stats['retransmitted_real'] += int(match[5])
            stats['fct'] = float(match[6])
            stats['avg_latency'] = float(match[7])
            stats['total_lost'] = stats['lost_real']
        
    return stats

def run_comparison():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    data_dir = "/data/fuyuhan/AI-HDLL-Test/WebsiteFingerprinting/data/20000"
    
    test_trace_path = os.path.join(data_dir, '0-0.cell')
    if not os.path.exists(test_trace_path):
        print(f"Error: Test trace not found at {test_trace_path}")
        return

    print(f"Running comparison over {NUM_RUNS} runs with Configs={CONFIGS}, LossRates={LOSS_RATES} and Fixed Seeds...")
    
    strategies = ['A', 'B', 'C', 'D']
    # Structure: results[loss_rate][strategy] = [run1_stats, run2_stats, ...]
    all_results = {loss_rate: {s: [] for s in strategies} for loss_rate in LOSS_RATES}

    with tempfile.TemporaryDirectory() as temp_input_dir:
        shutil.copy(test_trace_path, temp_input_dir)
        
        for i in range(NUM_RUNS):
            print(f"Run {i+1}/{NUM_RUNS}...", end='\r', flush=True)
            # Use a deterministic seed sequence so repeated executions are reproducible.
            run_seed = BASE_SEED + i
            
            for loss_rate in LOSS_RATES:
                for s in strategies:
                    res = run_strategy(s, temp_input_dir, base_dir, f"front_{s.lower()}_loss{str(loss_rate).replace('.', '_')}.log", run_seed, 'default', loss_rate)
                    if res:
                        all_results[loss_rate][s].append(res)
        print("\nRuns completed.")

    # Process and Print Results for each Loss Rate
    metrics = [
        'total_real', 'total_fec', 'total_dummy', 'lost_real', 'total_lost', 'recovered_real',
        'retransmitted_real', 'fct', 'avg_latency', 'unrecovered', 'residual_loss_rate',
        'recovery_rate', 'recover_latency_p50', 'recover_latency_p95', 'recover_latency_p99',
        'overhead_ratio', 'cost_per_recovered', 'goodput', 'recovery_efficiency',
        'recovered_by_retrans', 'lost_but_delivered'
    ]
    
    for loss_rate in LOSS_RATES:
        print("\n" + "="*130)
        print(f"RESULTS FOR LOSS_RATE = {loss_rate}")
        print("="*130)
        print(f"{'Metric (Avg over ' + str(NUM_RUNS) + ' runs)':<30} | {'Strategy A':<15} | {'Strategy B':<15} | {'Strategy C':<15} | {'Strategy D':<15}")
        print("-" * 130)
        
        final_stats = {}
        for s in strategies:
            results_list = all_results[loss_rate][s]
            if not results_list:
                final_stats[s] = {k: 'N/A' for k in metrics}
                continue
                
            avg_res = {}
            for k in metrics:
                values = [r[k] for r in results_list]
                avg_res[k] = statistics.mean(values)
            final_stats[s] = avg_res
            
        display_metrics = [
            ('Total Real', 'total_real'),
            ('FEC Packets', 'total_fec'),
            ('Dummy Packets', 'total_dummy'),
            #('Lost Real', 'lost_real'),
            ('total Lost', 'total_lost'),
            ('Recovered', 'recovered_real'),
            ('Recovered by Retrans', 'recovered_by_retrans'),
            ('Retransmitted', 'retransmitted_real'),
            ('Flow Completion Time (s)', 'fct'),
            ('Avg Packet Latency (s)', 'avg_latency'),
            #('Unrecovered', 'unrecovered'),
            #('Residual Loss Rate', 'residual_loss_rate'),
            #('Recovery Rate', 'recovery_rate'),
            ('Recover Latency P50 (s)', 'recover_latency_p50'),
            ('Recover Latency P95 (s)', 'recover_latency_p95'),
            ('Recover Latency P99 (s)', 'recover_latency_p99'),
            #('Overhead Ratio', 'overhead_ratio'),
            #('Cost Per Recovered', 'cost_per_recovered'),
            #('Goodput', 'goodput'),
            #('Recovery Efficiency', 'recovery_efficiency'),
            #('Lost but Delivered', 'lost_but_delivered')
        ]
        
        for label, key in display_metrics:
            row_str = f"{label:<30}"
            for s in strategies:
                val = final_stats[s].get(key, 0)
                if isinstance(val, float): val_str = f"{val:.4f}"
                else: val_str = str(val)
                row_str += f" | {val_str:<15}"
            print(row_str)
        print("="*130)

if __name__ == "__main__":
    run_comparison()
