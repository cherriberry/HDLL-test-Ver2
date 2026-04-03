import pandas as pd
import matplotlib.pyplot as plt
import seaborn as sns
import os

# Set style
sns.set_theme(style="whitegrid")

# Configuration
INPUT_FILE = "/data/fuyuhan/AI-HDLL-Test/WebsiteFingerprinting-after/comprehensive_results_2026-03-20 17:57:55.csv"
OUTPUT_FILE = "combined_results_one_chart.png"

def load_data(filepath):
    """Loads the CSV data."""
    if not os.path.exists(filepath):
        print(f"Error: File {filepath} not found.")
        return None
    return pd.read_csv(filepath)

def plot_combined_chart(df):
    """Generates a single figure with subplots for Latency and FCT."""
    
    # Pre-process label for legend
    # Combine Defense and Strategy into one label
    df['Label'] = df['Defense'] + " (" + df['Strategy'] + ")"
    
    # Sort to ensure consistent colors
    df = df.sort_values(by=['Label', 'MaxInflight', 'LossRate'])

    # Create figure with 2 subplots side-by-side
    fig, axes = plt.subplots(1, 2, figsize=(20, 8))
    
    # ---------------------------------------------------------
    # Plot 1: Average Latency
    # ---------------------------------------------------------
    sns.lineplot(
        data=df, 
        x='LossRate', 
        y='AvgLatency', 
        hue='Label', 
        style='MaxInflight',  # Differentiate Inflight by line style
        markers=True, 
        dashes=True,
        ax=axes[0],
        palette='tab10',
        linewidth=2.5,
        markersize=8
    )
    
    axes[0].set_title('Average Packet Latency vs Loss Rate', fontsize=16)
    axes[0].set_xlabel('Loss Rate', fontsize=14)
    axes[0].set_ylabel('Avg Latency (s)', fontsize=14)
    axes[0].grid(True, linestyle='--', alpha=0.7)
    axes[0].legend(title='Defense (Strategy)', bbox_to_anchor=(1.05, 1), loc='upper left')

    # ---------------------------------------------------------
    # Plot 2: Flow Completion Time (FCT)
    # ---------------------------------------------------------
    sns.lineplot(
        data=df, 
        x='LossRate', 
        y='AvgFCT', 
        hue='Label', 
        style='MaxInflight', 
        markers=True, 
        dashes=True,
        ax=axes[1],
        palette='tab10',
        linewidth=2.5,
        markersize=8
    )
    
    axes[1].set_title('Average Flow Completion Time (FCT) vs Loss Rate', fontsize=16)
    axes[1].set_xlabel('Loss Rate', fontsize=14)
    axes[1].set_ylabel('Avg FCT (s)', fontsize=14)
    axes[1].grid(True, linestyle='--', alpha=0.7)
    # Remove duplicate legend if needed, or keep for clarity
    axes[1].legend(title='Defense (Strategy)', bbox_to_anchor=(1.05, 1), loc='upper left')

    # Adjust layout to prevent overlap
    plt.tight_layout()
    
    # Save the figure
    plt.savefig(OUTPUT_FILE, dpi=300, bbox_inches='tight')
    print(f"Combined plot saved to {OUTPUT_FILE}")

if __name__ == "__main__":
    df = load_data(INPUT_FILE)
    if df is not None:
        plot_combined_chart(df)

