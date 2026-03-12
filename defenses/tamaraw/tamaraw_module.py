from front_module import BaseDefense
import math

class TamarawDefense(BaseDefense):
    def __init__(self, direction, config):
        self.direction = direction
        self.padl = int(config.get('padl', 50))
        
        # 模拟 AnoaTime 的固定速率
        # OUT = 0.04s, IN = 0.012s
        self.rate = 0.04 if direction == 1 else 0.012
        
        self.packet_count = 0
        self.next_send_time = 0.0
        
        # 为了符合 Tamaraw 分桶逻辑：总包数要补齐到 padl 的倍数加随机扰动
        # 这里是动态实现，所以我们要实时决策：
        # 如果 Real 包还没发完，我们就按固定速率发
        # 如果 Real 发完了，我们要继续发 Dummy 直到满足 L 桶大小

    def get_packet(self, current_time, has_trace, inflight):
        if current_time >= self.next_send_time:
            # 这里的 Tamaraw 发送核心：
            # 如果调度器没发这个时刻的 REAL 包，我们可以填补 DUMMY
            # 这里的 get_packet 是在确定 Real 没发的情况下调用的
            
            # 暂时满足计时器
            self.next_send_time += self.rate
            self.packet_count += 1
            
            # 只有在 Real 包没到或已消耗时才调用此函数产生 Dummy
            return {
                'length': (512 if self.direction == 1 else -512),
                'metadata': {'type': 'DUMMY', 'strategy': 'TAMARAW'},
                'original_ts': current_time
            }
        return None
