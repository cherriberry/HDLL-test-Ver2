from front_module import BaseDefense
import random
import os
import glob
import numpy as np
import constants as glue_ct

class GlueDefense(BaseDefense):
    def __init__(self, direction, noise=False, traces_path=""):
        self.direction = direction
        self.noise = noise
        self.traces_path = traces_path
        
        self.wait_time = 10 
        self.next_noise_time = float('inf')
        self.noise_ptr = 0
        self.noise_trace = []
        
        # 如果启用噪声混入 (Glue 的核心特性)
        if self.noise:
            self.load_noise_trace()

    def load_noise_trace(self):
        # 模拟 Glue 的 choose_site 
        # 选一个 non-sensitive 的轨迹作为背景噪音
        try:
            # 简化：从 traces_path 里随机选
            files = glob.glob(self.traces_path + '/*.cell')
            if not files: return
            noise_file = random.choice(files)
            # 加载并作为噪声模板
            with open(noise_file, 'r') as f:
                for line in f:
                    ts, length = line.strip().split(glue_ct.TRACE_SEP)
                    # 只记录该方向的
                    if (int(length) > 0 and self.direction == 1) or (int(length) < 0 and self.direction == -1):
                         self.noise_trace.append(float(ts))
            
            # 混入起始点：10秒后
            start_offset = 10.0
            self.noise_trace = [ts + start_offset for ts in self.noise_trace]
            self.noise_ptr = 0
            if self.noise_trace:
                self.next_noise_time = self.noise_trace[0]
        except:
             pass

    def get_packet(self, current_time, has_trace, inflight):
        # 核心：噪声混入
        if self.noise and self.noise_ptr < len(self.noise_trace):
            if current_time >= self.noise_trace[self.noise_ptr]:
                self.noise_ptr += 1
                return {
                    'length': 512 * self.direction,
                    'metadata': {'type': 'DUMMY', 'strategy': 'GLUE_NOISE'},
                    'original_ts': current_time
                }
        return None
