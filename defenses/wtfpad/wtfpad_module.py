from front_module import BaseDefense
import sys
import os

# 导入 WTFPAD 原有的直方图采样逻辑
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
import histograms as histo
import constants as wtf_ct

class WtfpadDefense(BaseDefense):
    def __init__(self, direction, config):
        self.direction = direction # OUT=1, IN=-1
        self.state = wtf_ct.BURST # 初始进入 BURST 状态
        
        # 加载直方图分布 (从 AdaptiveSimulator 逻辑简化)
        # 这里假设配置已经由 main.py 处理好传入
        self.histograms = config.get('histograms') 
        # config['histograms'][state][direction][on] -> histogram object
        
        self.next_dummy_time = float('inf')
        self.schedule_next_dummy(0.0)

    def schedule_next_dummy(self, current_time):
        # 根据当前状态从直方图采样下一个 timeout
        # simplified for brevity: 
        # 在真实 wtfpad 逻辑中，它会根据是否是 'snd' 或 'rcv' 端来采样
        # 这里统一用基础逻辑：
        h = self.histograms[self.state][self.direction]['snd']
        if h:
            timeout = h.random_sample()
            self.next_dummy_time = current_time + timeout
        else:
            self.next_dummy_time = float('inf')

    def get_packet(self, current_time, has_trace, inflight):
        # 状态机更新逻辑
        # 如果当前时间到了 dummy 时间，产生一个 dummy
        if current_time >= self.next_dummy_time:
            self.schedule_next_dummy(current_time)
            return {
                'length': 512 * self.direction, # Tor cell 大小
                'metadata': {'type': 'DUMMY', 'strategy': 'WTFPAD'},
                'original_ts': current_time
            }
        return None

    def on_real_packet(self, current_time):
        """当发/收到真实包时，WTF-PAD 需要重置状态机"""
        if self.state == wtf_ct.WAIT:
            self.state = wtf_ct.BURST
        self.schedule_next_dummy(current_time)
