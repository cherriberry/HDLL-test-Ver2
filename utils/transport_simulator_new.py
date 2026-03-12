import heapq
import random
import json
import logging
import sys
import math
import threading
import queue as queue_module

logger = logging.getLogger('transport_sim')
logging.basicConfig(level=logging.INFO)

class TransportSimulator:
    #def __init__(self, loss_rate=0.0, rtt=0.1, max_inflight=20, ssthresh = 64, seed=None, debug_log_path=None, external_fec_rate=0.0):
    def __init__(self, loss_rate=0.0, rtt=0.1, max_inflight=25, origin_wd = 5, ssthresh = 15, seed=None, debug_log_path=None, external_fec_rate=0.0):

        self.loss_rate = loss_rate
        self.rtt = rtt
        self.max_inflight = max_inflight 
        self.current_wd = origin_wd # 初始窗口大小
        self.ssthresh = ssthresh # 慢启动阈值
        self.seed = seed
        self.debug_log_path = debug_log_path
        self.external_fec_rate = external_fec_rate
        if seed:
            random.seed(seed)
            
        # State for Gaussian Elimination (per-direction, each only accessed by one thread)
        self.gaussian_equations = {1: [], -1: []}
        # State for Strategy B (MDS Block)
        self.strategy_b_state = {1: {}, -1: {}}
        
        # Debug Log File Handle
        self.log_file = None
        self._log_lock = threading.Lock()

    def _log_event(self, event_type, details):
        if self.log_file:
            with self._log_lock:
                self.log_file.write(f"[{event_type}] {details}\n")

    def _is_real(self, packet):
        meta = packet[2] if len(packet) > 2 else {}
        if not meta:
            return True
        if meta.get('type') in ['FEC', 'DUMMY']:
            return False
        return True

    def _apply_external_fec(self, trace):
        new_trace = []
        block_size = 10
        
        # State per direction
        # 1: Client->Server, -1: Server->Client
        buffers = {1: [], -1: []}
        block_ids = {1: 0, -1: 0}
        
        for p in trace:
            new_trace.append(p)
            
            ts = p[0]
            length = p[1]
            meta = p[2] if len(p) > 2 else {}
            
            # Check if real
            is_real = True
            if meta and meta.get('type') in ['FEC', 'DUMMY']:
                is_real = False
            
            if is_real:
                direction = 1 if length > 0 else -1
                buffers[direction].append(p)
                
                if len(buffers[direction]) == block_size:
                    # Inject FEC
                    fec_count = int(math.ceil(block_size * self.external_fec_rate))
                    current_block_id = block_ids[direction]
                    for i in range(fec_count):
                        fec_meta = {
                            'type': 'FEC',
                            'block_id': current_block_id,
                            'protected_count': block_size,
                            'info': 'External FEC'
                        }
                        fec_len = 1 if direction == 1 else -1 
                        new_trace.append([ts, fec_len, fec_meta])
                    
                    buffers[direction] = []
                    block_ids[direction] += 1
        
        # Flush remaining buffers
        for direction in [1, -1]:
            if buffers[direction]:
                count = len(buffers[direction])
                current_fec_count = int(math.ceil(count * self.external_fec_rate))
                if current_fec_count > 0:
                    last_p = buffers[direction][-1]
                    ts = last_p[0]
                    current_block_id = block_ids[direction]
                    for i in range(current_fec_count):
                        fec_meta = {
                            'type': 'FEC',
                            'block_id': current_block_id,
                            'protected_count': count,
                            'info': 'External FEC Partial'
                        }
                        fec_len = 1 if direction == 1 else -1
                        new_trace.append([ts, fec_len, fec_meta])
        
        return new_trace

    def simulate(self, trace, fec_strategy='A', defense_module=None):
        """Main entry point. Now accepts dynamic modules."""
        random.seed(self.seed)

        if self.external_fec_rate > 0:
            trace = self._apply_external_fec(trace)

        if self.debug_log_path:
            try:
                self.log_file = open(self.debug_log_path, 'w')
                self.log_file.write(
                    f"Simulation Start: Loss={self.loss_rate}, RTT={self.rtt}, "
                    f"max_inflight={self.max_inflight}, Seed={self.seed}\n")
            except Exception as e:
                print(f"Failed to open debug log: {e}")

        # Reset per-direction state
        self.gaussian_equations = {1: [], -1: []}
        self.strategy_b_state = {1: {}, -1: {}}

        # ---------- Pre-process & split real trace ----------
        stats = {
            'total_real': 0, 'total_fec': 0, 'total_dummy': 0,
            'lost_real': 0, 'recovered_real': 0, 'retransmitted_real': 0,
            'total_latency': 0.0, 'acks_received' : 0
        }

        client_trace = []   # REAL packets with direction = 1
        server_trace = []   # REAL packets with direction = -1

        for p in trace:
            # 此时的 trace 应该是纯 REAL 数据（如果是从 main.py 传进来）
            pkt_info = {
                'original_ts': p[0],
                'length': p[1],
                'metadata': p[2] if len(p) > 2 else {},
                'is_real': True, # 假设输入的都是 real
                'sim_id': None,
                'retrans_count': 0,
                'delivered': False,
                'acked': False
            }
            stats['total_real'] += 1
            if pkt_info['length'] > 0:
                client_trace.append(pkt_info)
            else:
                server_trace.append(pkt_info)

        # ---------- Channels (thread-safe) ----------
        # Items: (arrival_ts, tag, pkt)
        # tag = 'DATA' | 'ACK' | 'DONE'
        c2s_channel = queue_module.Queue()   # Client → Server
        s2c_channel = queue_module.Queue()   # Server → Client

        # ---------- Shared state ----------
        lock = threading.Lock()
        lost_real_packets = {1: {}, -1: {}}
        final_trace = []

        # ---------- Start threads ----------
        # 注意：这里需要根据具体的防御和FEC实例化对应的模块对象
        from fec_injector import FECModule
        
        # 客户端（发送端）的模块
        client_fec = FECModule(fec_strategy, direction=1)
        client_defense = defense_module[1] if defense_module else None

        # 服务端（接收端）的模块
        server_fec = FECModule(fec_strategy, direction=-1)
        server_defense = defense_module[-1] if defense_module else None

        client_thread = threading.Thread(
            target=self._endpoint_loop,
            args=("Client", client_trace, 1,
                  c2s_channel, s2c_channel,
                  random.Random(self.seed), lock, lost_real_packets, final_trace, stats,
                  client_fec, client_defense),
            daemon=True)

        server_thread = threading.Thread(
            target=self._endpoint_loop,
            args=("Server", server_trace, -1,
                  s2c_channel, c2s_channel,
                  random.Random((self.seed or 0) + 7919), lock, lost_real_packets, final_trace, stats,
                  server_fec, server_defense),
            daemon=True)

        client_thread.start()
        server_thread.start()
        client_thread.join(timeout=60)
        server_thread.join(timeout=60)


        # ---------- Post-processing ----------
        final_trace.sort(key=lambda x: x[0])

        # 流完成时间
        fct = 0.0
        for i in range(len(final_trace) - 1, -1, -1):
            if self._is_real(final_trace[i]):
                fct = final_trace[i][0]
                break
        
        # 平均时延
        avg_latency = (stats['total_latency'] / stats['total_real']
                       if stats['total_real'] > 0 else 0.0)

        # Log final stats
        stats_line = (
            f"[TransportSimulator] Stats: "
            f"Total Real={stats['total_real']}, FEC={stats['total_fec']}, "
            f"Dummy={stats['total_dummy']}, Lost={stats['lost_real']}, "
            f"Recovered={stats['recovered_real']}, "
            f"Retransmitted={stats['retransmitted_real']}, "
            f"FCT={fct:.4f}, AvgLatency={avg_latency:.4f}")
        print(stats_line, flush=True)

        if self.debug_log_path:
            with open(self.debug_log_path, 'a') as f:
                f.write(stats_line + '\n')
        if self.log_file:
            self.log_file.close()

        return final_trace

    # ------------------------------------------------------------------
    #  _endpoint_loop  — runs inside each thread (Client / Server)
    # ------------------------------------------------------------------
    def _endpoint_loop(self, name, my_trace, send_dir,
                       out_channel, in_channel,
                       rng, lock, lost_real_packets, final_trace, stats, 
                       fec_module=None, defense_module=None):
        """
        One endpoint's main loop.
          name       : "Client" / "Server" (for logging)
          my_trace   : packets this endpoint sends (already filtered by direction)
          send_dir   : 1 (Client→Server) or -1 (Server→Client)
          out_channel: queue to put outgoing packets into
          in_channel : queue to read incoming packets from
          rng        : thread-local Random instance
          lock       : threading.Lock for shared state
          lost_real_packets, final_trace, stats : shared state
        """
        recv_dir = -send_dir #如果 send_dir = 1（客户端发送），则 recv_dir = -1（接收服务器数据）

        local_events = []       # 事件最小堆heapq: (ts, counter, etype, pkt)
        event_counter = 0                  # event counter (for stable heap ordering)
        inflight = 0
        sid_counter = 0
        ct = 0.0                # current logical time
        ti = 0                  # trace index

        # 线程结束信号
        other_done = False
        my_done_sent = False

        while True:
            # ---- Phase 1: drain incoming channel ----
            while True:
                try: # 优先处理接收到的信号，以免错过DONE或ACK/DATA导致死锁
                    arr_ts, tag, pkt = in_channel.get_nowait()
                    if tag == 'DONE': # 全部传输完成
                        other_done = True
                    elif tag == 'DATA': # 收到数据包，加入事件堆 DATA: 对方发过来一个数据包了
                        heapq.heappush(local_events, (arr_ts, event_counter, 'ARRIVAL', pkt))
                        event_counter += 1
                    elif tag == 'ACK': # 收到ACK，加入事件堆。ACK: 对方收到我发的数据包了
                        heapq.heappush(local_events, (arr_ts, event_counter, 'GOT_ACK', pkt))
                        event_counter += 1
                except queue_module.Empty:
                    break

            # ---- Phase 2: check if I can signal DONE ----
            has_trace = ti < len(my_trace)
            has_events = len(local_events) > 0

            if not has_trace and inflight <= 0 and not my_done_sent:
                # 假如防御模块还有包要发，可能还不能 DONE？
                # 这里暂且按原逻辑，REAL 完了就 DONE
                out_channel.put((float('inf'), 'DONE', None))
                my_done_sent = True

            # ---- Phase 3: termination ---- # 终止条件
            if my_done_sent and other_done and not has_events:
                break

            # If idle, briefly block on incoming channel
            if not has_trace and not has_events: # 如果没有事件且没有数据要发了，就等一会儿看看对面还有没有什么信号过来，避免死锁
                try:
                    item = in_channel.get(timeout=0.05) # 等待对面发过来一个信号，避免死锁
                    arr_ts, tag, pkt = item
                    if tag == 'DONE': other_done = True
                    elif tag == 'DATA':
                        heapq.heappush(local_events, (arr_ts, event_counter, 'ARRIVAL', pkt))
                        event_counter += 1
                    elif tag == 'ACK':
                        heapq.heappush(local_events, (arr_ts, event_counter, 'GOT_ACK', pkt))
                        event_counter += 1
                except queue_module.Empty:
                    pass
                # 这里即便没有网络事件，也要继续循环，因为防御模块可能时间到了
                # continue 

            # ---- Phase 4: Dynamic Send Decision ----
            pkt_to_send = None
            pkt_type = "NONE"

            if inflight < self.current_wd:
                # 1. Real Packet (Highest Priority)
                if has_trace:
                    if my_trace[ti]['original_ts'] <= ct:
                        pkt_to_send = my_trace[ti]
                        ti += 1
                        pkt_type = "REAL"
                
                # 2. FEC Packet
                if not pkt_to_send and fec_module:
                    pkt_raw = fec_module.get_packet(ct)
                    if pkt_raw:
                        pkt_to_send = {
                            'original_ts': ct,
                            'length': pkt_raw['length'],
                            'metadata': pkt_raw['metadata'],
                            'is_real': False,
                            'sim_id': None, 'retrans_count': 0, 'delivered': False, 'acked': False
                        }
                        pkt_type = "FEC"

                # 3. Defense Dummy
                if not pkt_to_send and defense_module:
                    pkt_raw = defense_module.get_packet(ct, has_trace, inflight)
                    if pkt_raw:
                        pkt_to_send = {
                            'original_ts': ct,
                            'length': pkt_raw['length'],
                            'metadata': pkt_raw['metadata'],
                            'is_real': False,
                            'sim_id': None, 'retrans_count': 0, 'delivered': False, 'acked': False
                        }
                        pkt_type = "DUMMY"

            # ---- Phase 4a: Send execution ----
            if pkt_to_send:
                if pkt_to_send['is_real'] and pkt_to_send['sim_id'] is None:
                    sid_counter += 1
                    pkt_to_send['sim_id'] = sid_counter
                    # 告知 FEC 记录 REAL 发送
                    if fec_module: fec_module.record_sent(pkt_to_send)

                inflight += 1
                
                # 统计
                with lock:
                    if pkt_type == "FEC": stats['total_fec'] += 1
                    elif pkt_type == "DUMMY": stats['total_dummy'] += 1

                is_lost = rng.random() < self.loss_rate
                if is_lost:
                    if pkt_to_send['is_real']:
                        with lock: stats['lost_real'] += 1
                        with lock: lost_real_packets[send_dir][pkt_to_send['sim_id']] = pkt_to_send
                        heapq.heappush(local_events, (ct + self.rtt * 1.5, event_counter, 'TIMEOUT', pkt_to_send))
                        event_counter += 1
                        # inflight stays +1 until ACK or recovery
                    else:
                        self._log_event("LOST_FEC_DUMMY",
                            f"endpoint={name}, ts={ct:.4f}")
                        # Lost non-real: release inflight after RTT
                        heapq.heappush(local_events,
                            (ct + self.rtt, event_counter, 'INFLIGHT_RELEASE', None))
                        event_counter += 1
                else:
                    # Successfully sent — deliver to other endpoint's channel
                    arrival_ts = ct + self.rtt / 2
                    out_channel.put((arrival_ts, 'DATA', pkt_to_send))

            # ---- Phase 4b: process network events (Arrivals/ACKs/Timeouts) ----
            # 如果没发包或者时间赶不上发包，处理一个事件
            next_trace_ts = my_trace[ti]['original_ts'] if has_trace else float('inf')
            next_event_ts = local_events[0][0] if has_events else float('inf')
            
            # 如果事件时间到了，或者我们这轮没发包（idle），处理一个事件来推进逻辑时钟
            if has_events and (next_event_ts <= ct or not pkt_to_send):
                ts, _, etype, p = heapq.heappop(local_events)
                ct = max(ct, ts) # 推进时钟

                if etype == 'ARRIVAL':
                    # Received a packet from the other endpoint
                    with lock:
                        final_trace.append([ct, p['length'], p['metadata']])

                    pkt_type = "REAL" if p['is_real'] else p['metadata'].get('type', 'DUMMY') # 获得键为type的，没有则返回DUMMY7
                    self._log_event("PACKET_ARRIVAL",
                        f"endpoint={name}, type={pkt_type}, dir={recv_dir}, "
                        f"ts={ct:.4f}, sim_id={p.get('sim_id','')}")

                    if p['is_real']:
                        # Check if this was a retransmission of a previously lost pkt
                        with lock:
                            if p['sim_id'] in lost_real_packets[recv_dir]: # 是重传
                                del lost_real_packets[recv_dir][p['sim_id']]
                                self._remove_recovered_id_from_equations(recv_dir, p['sim_id'])
                                self._log_event("RETRANS_ARRIVED",
                                    f"endpoint={name}, sim_id={p['sim_id']}, ts={ct:.4f}")

                        if not p['delivered']:
                            p['delivered'] = True
                            latency = ct - p['original_ts']
                            with lock:
                                stats['total_latency'] += latency
                    else:
                        # FEC / Dummy arrived — attempt recovery
                        with lock:
                            recovered_pkts = self._process_fec(p, lost_real_packets)
                        for rec_p in recovered_pkts:
                            with lock:
                                final_trace.append([ct, rec_p['length'], rec_p['metadata']])
                                stats['recovered_real'] += 1
                                stats['total_latency'] += ct - rec_p['original_ts']
                            self._log_event("RECOVERED",
                                f"endpoint={name}, sim_id={rec_p['sim_id']}, ts={ct:.4f}")
                            # Send ACK for recovered packet back to sender
                            ack_ts = ct + self.rtt / 2
                            out_channel.put((ack_ts, 'ACK', rec_p))

                    # Send ACK for this arrived packet back to sender
                    ack_ts = ct + self.rtt / 2
                    out_channel.put((ack_ts, 'ACK', p))

                elif etype == 'GOT_ACK':
                    # ACK received for a packet we sent
                    if p and not p['acked']:
                        p['acked'] = True
                        inflight -= 1
                        
                    # --- 拥塞控制逻辑开始 ---
                    if self.current_wd >= self.max_inflight:
                        self._log_event("GOT_ACK", f"Reach Max_Inflight:{self.max_inflight}")
                    elif self.current_wd < self.ssthresh:
                    # 1. 慢启动：每个 ACK 窗口加 1 (指数增长)
                        self.current_wd += 1
                    else:
                        # 2. 拥塞避免：每个 ACK 窗口加 1/cwnd (线性增长)
                        # 在模拟中，为了简化浮点运算，可以每收到 N 个 ACK 加 1，
                        # 或者直接用浮点数，因为模拟器是离散事件的，这没问题。
                        self.current_wd += 1.0 / self.max_inflight #保证线性
                    # --- 拥塞控制逻辑结束 ---
                    self._log_event("GOT_ACK",
                        f"endpoint={name}, sim_id={p.get('sim_id','')}, ts={ct:.4f}")

                elif etype == 'INFLIGHT_RELEASE':
                    inflight -= 1

                elif etype == 'TIMEOUT':
                    # 拥塞控制
                    
                    # 1. 记录旧窗口
                    old_cwnd = self.current_wd
    
                    # 2. 更新阈值 (乘法减)
                    self.ssthresh = max(self.current_wd / 2, 15) # 至少保留 20，减半
    
                    # 3. 重置窗口 (Tahoe 风格：直接重置到初始值)
                    self.current_wd = 5 
                    
                    self._log_event("CONGESTION_EVENT", 
                        f"Timeout! cwnd {old_cwnd:.2f} -> {self.current_wd}, ssthresh -> {self.ssthresh}")
                    
                    # 重传逻辑
                    if p['delivered'] or p['acked']:
                        continue
                    if p['is_real']:
                        p['retrans_count'] += 1
                        with lock:
                            stats['retransmitted_real'] += 1
                        self._log_event("TIMEOUT_RETRANS",
                            f"endpoint={name}, sim_id={p['sim_id']}, "
                            f"count={p['retrans_count']}, ts={ct:.4f}")

                        is_lost = rng.random() < self.loss_rate
                        if is_lost:
                            self._log_event("LOST_RETRANS",
                                f"endpoint={name}, sim_id={p['sim_id']}, ts={ct:.4f}")
                            heapq.heappush(local_events,
                                (ct + self.rtt * 1.5, event_counter, 'TIMEOUT', p))
                            event_counter += 1
                        else:
                            arrival_ts = ct + self.rtt / 2
                            out_channel.put((arrival_ts, 'DATA', p))
                            # Retransmission doesn't add new inflight
                            # (original inflight still held from initial send)

        # Thread exits — signal DONE if not already
        if not my_done_sent:
            out_channel.put((float('inf'), 'DONE', None))

    def _remove_recovered_id_from_equations(self, direction, sim_id):
        new_eqs = []
        for eq in self.gaussian_equations[direction]:
            if sim_id in eq:
                eq.remove(sim_id)
            if eq:
                new_eqs.append(eq)
        self.gaussian_equations[direction] = new_eqs

    def _process_fec(self, fec_pkt, lost_real_packets):
        meta = fec_pkt['metadata']
        if not meta:
            return []
            
        direction = 1 if fec_pkt['length'] > 0 else -1
        recovered_ids = []
        
        # Strategy B: MDS Block Recovery
        if 'block_id' in meta:
            block_id = meta['block_id']
            protected_count = meta['protected_count']
            block_size = 10 
            
            if block_id not in self.strategy_b_state[direction]:
                self.strategy_b_state[direction][block_id] = {'fec_count': 0}
            
            self.strategy_b_state[direction][block_id]['fec_count'] += 1
            
            start_id = block_id * block_size + 1
            end_id = start_id + protected_count - 1
            
            lost_in_block = []
            for sim_id in lost_real_packets[direction]:
                if start_id <= sim_id <= end_id:
                    lost_in_block.append(sim_id)
            
            if self.strategy_b_state[direction][block_id]['fec_count'] >= len(lost_in_block):
                recovered_ids.extend(lost_in_block)

        # Strategy C (LT-like) or Strategy D (Gaussian Elimination)
        elif 'seed' in meta or 'start_id' in meta:
            unknowns = set()
            
            if 'seed' in meta: # Strategy C
                seed = meta['seed']
                degree = meta['degree']
                min_id = meta['min_id']
                max_id = meta['max_id']
                buffer_size = meta['buffer_size']
                
                # Reconstruct the set of IDs covered by this FEC packet
                # We need to replicate the exact logic from FECInjector
                # Ideally, we should import FECInjector or share the logic, but for now we duplicate it carefully.
                # Assuming history buffer was [min_id, ..., max_id] (contiguous)
                # NOTE: This assumption holds if no gaps in ID generation, which is true for our sim_id.
                
                # Re-seed random generator
                # We need to be careful about the random state. 
                # Using a local Random instance is safer to avoid messing up the global state.
                rng = random.Random(seed)
                
                # Reconstruct history buffer IDs
                # If buffer_size matches max_id - min_id + 1, it's contiguous.
                # If not, we might have an issue if we don't know the exact gaps.
                # In our simulation, sim_id is strictly increasing 1, 2, 3... so it should be contiguous.
                history_ids = list(range(min_id, max_id + 1))
                
                # In case the buffer was smaller than the range (e.g. sliding window popped old ones),
                # FECInjector logic: history_buffer.append(packet_id); if len > window: pop(0)
                # So the buffer is always a contiguous range of IDs [min, max].
                # Wait, if we pop(0), min_id increases. Yes.
                # So history_ids = list(range(min_id, max_id + 1)) is correct.
                
                if len(history_ids) != buffer_size:
                     # This might happen if our assumption about contiguous IDs is wrong.
                     # But given process_real_packet logic, it should be fine.
                     pass

                if history_ids:
                    selected_indices = rng.sample(range(len(history_ids)), degree)
                    covered_ids = [history_ids[i] for i in selected_indices]
                    
                    for sim_id in covered_ids:
                        if sim_id in lost_real_packets[direction]:
                            unknowns.add(sim_id)

            elif 'start_id' in meta: # Strategy D
                win_start = meta['start_id']
                win_end = meta['end_id']
                for sim_id in lost_real_packets[direction]:
                    if win_start <= sim_id <= win_end:
                        unknowns.add(sim_id)
            
            if unknowns:
                new_row = unknowns
                current_basis = self.gaussian_equations[direction]
                current_basis.append(new_row)
                
                new_basis = []
                current_basis.sort(key=lambda x: min(x) if x else float('inf'))
                
                for row in current_basis:
                    if not row: continue
                    while row:
                        pivot = min(row)
                        collision = None
                        for b_row in new_basis:
                            if min(b_row) == pivot:
                                collision = b_row
                                break
                        if collision:
                            row = row.symmetric_difference(collision)
                        else:
                            new_basis.append(row)
                            new_basis.sort(key=lambda x: min(x))
                            break
                
                self.gaussian_equations[direction] = new_basis
                
                for i in range(len(new_basis) - 1, -1, -1):
                    row = new_basis[i]
                    pivot = min(row)
                    for j in range(i):
                        if pivot in new_basis[j]:
                            new_basis[j] = new_basis[j].symmetric_difference(row)
                
                self.gaussian_equations[direction] = new_basis

                progress = True
                while progress:
                    progress = False
                    solved_vars = set()
                    for eq in self.gaussian_equations[direction]:
                        if len(eq) == 1:
                            solved_var = list(eq)[0]
                            if solved_var not in solved_vars:
                                solved_vars.add(solved_var)
                                recovered_ids.append(solved_var)
                                progress = True
                    if solved_vars:
                        new_eqs = []
                        for eq in self.gaussian_equations[direction]:
                            eq.difference_update(solved_vars)
                            if eq:
                                new_eqs.append(eq)
                        self.gaussian_equations[direction] = new_eqs

        recovered_pkts = []
        recovered_ids = list(set(recovered_ids))
        
        for rec_id in recovered_ids:
            if rec_id in lost_real_packets[direction]:
                p = lost_real_packets[direction][rec_id]
                del lost_real_packets[direction][rec_id]
                p['delivered'] = True 
                recovered_pkts.append(p)
                self._remove_recovered_id_from_equations(direction, rec_id)
                
        return recovered_pkts
