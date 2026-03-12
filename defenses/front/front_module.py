import numpy as np
import random

class BaseDefense:
    def get_packet(self, current_time, has_trace, inflight):
        """询问调度器是否有 Dummy 包要发"""
        return None

class FrontDefense(BaseDefense):
    def __init__(self, direction, config):
        self.direction = direction # 1 or -1
        # 从配置读参数
        self.min_wnd = float(config.get('min_wnd', 10))
        self.max_wnd = float(config.get('max_wnd', 10))
        self.client_dummy_pkt_num = int(config.get('client_dummy_pkt_num', 300))
        self.server_dummy_pkt_num = int(config.get('server_dummy_pkt_num', 300))
        
        # 为该流生成随机时间表
        wnd = random.uniform(self.min_wnd, self.max_wnd)
        num = self.client_dummy_pkt_num if direction == 1 else self.server_dummy_pkt_num
        
        # 预先生成本次流的 Dummy 时间戳 (Rayleigh 分布)
        # FRONT 原始逻辑是针对全过程的，动态模式下我们同样预生时间戳但分次弹出
        self.timestamps = sorted(np.random.rayleigh(wnd, num))
        self.ptr = 0

    def get_packet(self, current_time, has_trace, inflight):
        # 这里的 has_trace 对 FRONT 很有意义
        # 如果原始数据传完了，我们可以选择是否继续补位
        if self.ptr >= len(self.timestamps):
            return None
        
        # 由于 FRONT 的时间戳是相对起始包的，我们假设 current_time 已经对齐
        if current_time >= self.timestamps[self.ptr]:
            ts = self.timestamps[self.ptr]
            self.ptr += 1
            return {
                'length': 888 * self.direction,
                'metadata': {'type': 'DUMMY', 'strategy': 'FRONT'},
                'original_ts': ts
            }
        return None
