import heapq
import random
import json
import logging
import sys
import math
import threading
import queue as queue_module

# 版本：简化TCP拥塞控制逻辑。

logger = logging.getLogger('transport_sim')
logging.basicConfig(level=logging.INFO)

class TransportSimulator:
    #def __init__(self, loss_rate=0.0, rtt=0.1, max_inflight=20, ssthresh = 64, seed=None, debug_log_path=None, external_fec_rate=0.0):
    def __init__(self, loss_rate=0.0, rtt=0.1, max_inflight=20, seed=None, debug_log_path=None, external_fec_rate=0.0, origin_wd = 5, ssthresh = 15):

        self.loss_rate = loss_rate
        self.rtt = rtt
        self.max_inflight = max_inflight 
        self.origin_wd = origin_wd
        self.initial_ssthresh = ssthresh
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

    def simulate(self, trace):
        """Main entry point. Splits trace by direction, starts Client and Server threads."""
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

        # ---------- Pre-process & split trace ----------
        stats = {
            'total_real': 0, 'total_fec': 0, 'total_dummy': 0,
            'lost_real': 0, 'total_lost': 0, 'recovered_real': 0, 'retransmitted_real': 0,
            'total_latency': 0.0, 'acks_received' : 0,
            'lost_but_delivered': 0, 'recovered_by_retrans': 0,
            'total_real_bytes': 0.0, 'total_fec_bytes': 0.0, 'total_dummy_bytes': 0.0,
            'total_retrans_bytes': 0.0, 'delivered_real_bytes': 0.0,
            'recovery_latencies': []
        }

        client_trace = []   # packets with direction = 1  (Client → Server)
        server_trace = []   # packets with direction = -1 (Server → Client)

        for p in trace:
            pkt_info = {
                'original_ts': p[0],
                'length': p[1],
                'metadata': p[2] if len(p) > 2 else {},
                'is_real': self._is_real(p),
                'sim_id': None,
                'retrans_count': 0,
                'delivered': False,
                'acked': False,
                'last_send_ts': None,
                'rtt_sample_ok': True,
                'rto_backoff': 0,
                'first_loss_ts': None,
                'counted_lost_but_delivered': False
            }
            if pkt_info['is_real']:
                stats['total_real'] += 1
                stats['total_real_bytes'] += abs(pkt_info['length'])
            else:
                meta = pkt_info['metadata']
                if meta.get('type') == 'FEC':
                    stats['total_fec'] += 1
                    stats['total_fec_bytes'] += abs(pkt_info['length'])
                else:
                    stats['total_dummy'] += 1
                    stats['total_dummy_bytes'] += abs(pkt_info['length'])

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

        # ---------- Per-thread random generators ----------
        client_rng = random.Random(self.seed)
        server_rng = random.Random((self.seed or 0) + 7919)

        # ---------- Start threads ----------
        client_thread = threading.Thread(
            target=self._endpoint_loop,
            args=("Client", client_trace, 1,
                  c2s_channel, s2c_channel,
                  client_rng, lock, lost_real_packets, final_trace, stats),
            daemon=True)

        server_thread = threading.Thread(
            target=self._endpoint_loop,
            args=("Server", server_trace, -1,
                  s2c_channel, c2s_channel,
                  server_rng, lock, lost_real_packets, final_trace, stats),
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

        def _percentile(values, p):
            if not values:
                return 0.0
            sorted_vals = sorted(values)
            if len(sorted_vals) == 1:
                return sorted_vals[0]
            rank = (len(sorted_vals) - 1) * p
            low = int(math.floor(rank))
            high = int(math.ceil(rank))
            if low == high:
                return sorted_vals[low]
            weight = rank - low
            return sorted_vals[low] * (1.0 - weight) + sorted_vals[high] * weight

        unrecovered = max(stats['lost_real'] - stats['lost_but_delivered'], 0)
        residual_lost_rate = (unrecovered / stats['total_real']) if stats['total_real'] > 0 else 0.0
        recovered_rate = (stats['lost_but_delivered'] / stats['lost_real']) if stats['lost_real'] > 0 else 0.0
        recover_latency_p50 = _percentile(stats['recovery_latencies'], 0.50)
        recover_latency_p95 = _percentile(stats['recovery_latencies'], 0.95)
        recover_latency_p99 = _percentile(stats['recovery_latencies'], 0.99)
        overhead_bytes = stats['total_fec_bytes'] + stats['total_retrans_bytes'] + stats['total_dummy_bytes']
        overhead_ratio = (overhead_bytes / stats['total_real_bytes']) if stats['total_real_bytes'] > 0 else 0.0
        cost_per_recovered = (overhead_bytes / stats['lost_but_delivered']) if stats['lost_but_delivered'] > 0 else 0.0
        goodput = (stats['delivered_real_bytes'] / fct) if fct > 0 else 0.0
        baseline_residual = (stats['lost_real'] / stats['total_real']) if stats['total_real'] > 0 else 0.0
        residual_reduction = max(baseline_residual - residual_lost_rate, 0.0)
        recovery_efficiency = (residual_reduction / overhead_ratio) if overhead_ratio > 0 else 0.0
        # Log final stats
        stats_line = (
            f"[TransportSimulator] Stats: "
            f"Total Real={stats['total_real']}, FEC={stats['total_fec']}, "
            f"Dummy={stats['total_dummy']}, Lost={stats['lost_real']}, "
            f"Recovered={stats['recovered_real']}, "
            f"Retransmitted={stats['retransmitted_real']}, "
            f"FCT={fct:.4f}, AvgLatency={avg_latency:.4f}, "
            f"Unrecovered={unrecovered}, ResidualLossRate={residual_lost_rate:.6f}, "
            f"RecoveryRate={recovered_rate:.6f}, RecoverLatencyP50={recover_latency_p50:.6f}, "
            f"RecoverLatencyP95={recover_latency_p95:.6f}, RecoverLatencyP99={recover_latency_p99:.6f}, "
            f"OverheadRatio={overhead_ratio:.6f}, CostPerRecovered={cost_per_recovered:.6f}, "
            f"Goodput={goodput:.6f}, RecoveryEfficiency={recovery_efficiency:.6f}, "
            f"RecoveredByRetrans={stats['recovered_by_retrans']}, LostButDelivered={stats['lost_but_delivered']}")
        print(stats_line, flush=True)

        self.last_stats = {
            'total_real': stats['total_real'],
            'total_fec': stats['total_fec'],
            'total_dummy': stats['total_dummy'],
            'lost_real': stats['lost_real'],
            'total_lost': stats['total_lost'],
            'recovered_real': stats['recovered_real'],
            'retransmitted_real': stats['retransmitted_real'],
            'fct': fct,
            'avg_latency': avg_latency,
            'unrecovered': unrecovered,
            'residual_loss_rate': residual_lost_rate,
            'recovery_rate': recovered_rate,
            'recover_latency_p50': recover_latency_p50,
            'recover_latency_p95': recover_latency_p95,
            'recover_latency_p99': recover_latency_p99,
            'overhead_ratio': overhead_ratio,
            'cost_per_recovered': cost_per_recovered,
            'goodput': goodput,
            'recovery_efficiency': recovery_efficiency,
            'recovered_by_retrans': stats['recovered_by_retrans'],
            'lost_but_delivered': stats['lost_but_delivered']
        }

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
                       rng, lock, lost_real_packets, final_trace, stats):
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
        current_wd = float(self.origin_wd)
        ssthresh = float(self.initial_ssthresh)

        # CUBIC congestion control state
        cubic_c = 0.4
        cubic_beta = 0.7
        cubic_w_max = max(current_wd, 1.0)
        cubic_epoch_start = None
        cubic_origin_point = current_wd
        cubic_k = 0.0

        # Adaptive RTO (Jacobson/Karels + Karn)
        srtt = None
        rttvar = None
        rtt_alpha = 1.0 / 8.0
        rtt_beta = 1.0 / 4.0
        min_rto = max(self.rtt, 0.05)
        max_rto = max(self.rtt * 60.0, min_rto)
        base_rto = max(self.rtt * 1.5, min_rto)

        def current_rto():
            if srtt is None or rttvar is None:
                return base_rto
            return min(max(srtt + 4.0 * rttvar, min_rto), max_rto)

        def cubic_on_ack(now_ts):
            nonlocal current_wd, cubic_epoch_start, cubic_origin_point, cubic_k

            if cubic_epoch_start is None:
                cubic_epoch_start = now_ts
                cubic_origin_point = current_wd
                if cubic_w_max > current_wd:
                    cubic_k = ((cubic_w_max - current_wd) / cubic_c) ** (1.0 / 3.0)
                else:
                    cubic_k = 0.0

            t = now_ts - cubic_epoch_start
            target_w = cubic_origin_point + cubic_c * ((t - cubic_k) ** 3)

            if target_w > current_wd:
                increment = (target_w - current_wd) / max(current_wd, 1.0)
                current_wd += max(increment, 1.0 / max(current_wd, 1.0))
            else:
                # TCP-friendly minimum increase when CUBIC target is below current window.
                current_wd += 1.0 / max(current_wd, 1.0)

            current_wd = min(current_wd, float(self.max_inflight))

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
                    if tag == 'DONE':
                        other_done = True
                    elif tag == 'DATA':
                        heapq.heappush(local_events, (arr_ts, event_counter, 'ARRIVAL', pkt))
                        event_counter += 1
                    elif tag == 'ACK':
                        heapq.heappush(local_events, (arr_ts, event_counter, 'GOT_ACK', pkt))
                        event_counter += 1
                except queue_module.Empty: # 没有收到任何信号，继续下一轮循环检查状态
                    pass
                continue

            # ---- Phase 4: decide — send or process event ----
            next_trace_ts = my_trace[ti]['original_ts'] if has_trace else float('inf')
            next_event_ts = local_events[0][0] if has_events else float('inf')
            # 时间戳较小的优先处理，但前提是发送要满足inflight限制和时序要求
            
            can_send = has_trace and inflight < current_wd
            if can_send:
                if max(ct, next_trace_ts) > next_event_ts:
                    can_send = False

            # ---- Phase 4a: SEND ----
            if can_send:
                pkt_info = my_trace[ti]
                ct = max(ct, pkt_info['original_ts'])

                if pkt_info['is_real'] and pkt_info['sim_id'] is None:
                    sid_counter += 1
                    pkt_info['sim_id'] = sid_counter

                inflight += 1
                ti += 1

                pkt_type = "REAL" if pkt_info['is_real'] else pkt_info['metadata'].get('type', 'DUMMY')
                self._log_event("PACKET_SEND",
                    f"endpoint={name}, type={pkt_type}, dir={send_dir}, "
                    f"ts={ct:.4f}, sim_id={pkt_info.get('sim_id','')}")

                pkt_info['last_send_ts'] = ct

                is_lost = rng.random() < self.loss_rate

                if is_lost:
                    if pkt_info['is_real']:
                        with lock:
                            stats['total_lost'] += 1
                        if pkt_info.get('first_loss_ts') is None:
                            pkt_info['first_loss_ts'] = ct
                            
                        if pkt_info['retrans_count'] == 0: # 没有重传过才算丢包，重传的丢包不再统计丢包数（但会统计重传次数）
                            with lock: # 更新丢包统计，因为是在访问共同的统计数据所以需要lock
                                stats['lost_real'] += 1
                            self._log_event("LOST_REAL",
                                f"endpoint={name}, sim_id={pkt_info['sim_id']}, ts={ct:.4f}")
                        with lock:
                            lost_real_packets[send_dir][pkt_info['sim_id']] = pkt_info
                        # Schedule retransmission timeout
                        timeout_delay = current_rto() * (2 ** pkt_info.get('rto_backoff', 0))
                        heapq.heappush(local_events,
                            (ct + timeout_delay, event_counter, 'TIMEOUT', pkt_info))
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
                    out_channel.put((arrival_ts, 'DATA', pkt_info))
                    # inflight released when ACK comes back (GOT_ACK)

            # ---- Phase 4b: process local event ----
            elif has_events:
                ts, _, etype, p = heapq.heappop(local_events)
                ct = ts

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
                        was_lost_and_pending = False
                        with lock:
                            if p['sim_id'] in lost_real_packets[recv_dir]: # 是重传
                                was_lost_and_pending = True
                                del lost_real_packets[recv_dir][p['sim_id']]
                                self._remove_recovered_id_from_equations(recv_dir, p['sim_id'])
                                self._log_event("RETRANS_ARRIVED",
                                    f"endpoint={name}, sim_id={p['sim_id']}, ts={ct:.4f}")

                        if was_lost_and_pending and (not p['counted_lost_but_delivered']):
                            recover_latency = (ct - p['first_loss_ts']) if p.get('first_loss_ts') is not None else 0.0
                            with lock:
                                stats['lost_but_delivered'] += 1
                                stats['recovered_by_retrans'] += 1
                                stats['recovery_latencies'].append(recover_latency)
                            p['counted_lost_but_delivered'] = True

                        if not p['delivered']:
                            p['delivered'] = True
                            latency = ct - p['original_ts']
                            with lock:
                                stats['total_latency'] += latency
                                stats['delivered_real_bytes'] += abs(p['length'])
                    else:
                        # FEC / Dummy arrived — attempt recovery
                        with lock:
                            recovered_pkts = self._process_fec(p, lost_real_packets)
                        for rec_p in recovered_pkts:
                            if not rec_p['counted_lost_but_delivered']:
                                recover_latency = (ct - rec_p['first_loss_ts']) if rec_p.get('first_loss_ts') is not None else 0.0
                                with lock:
                                    stats['lost_but_delivered'] += 1
                                    stats['recovery_latencies'].append(recover_latency)
                                rec_p['counted_lost_but_delivered'] = True
                            with lock:
                                final_trace.append([ct, rec_p['length'], rec_p['metadata']])
                                stats['recovered_real'] += 1
                                stats['total_latency'] += ct - rec_p['original_ts']
                                stats['delivered_real_bytes'] += abs(rec_p['length'])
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
                        p['rto_backoff'] = 0

                        if p['is_real'] and p.get('rtt_sample_ok') and p.get('last_send_ts') is not None:
                            sample_rtt = max(ct - p['last_send_ts'], 1e-6)
                            if srtt is None:
                                srtt = sample_rtt
                                rttvar = sample_rtt / 2.0
                            else:
                                rttvar = (1.0 - rtt_beta) * rttvar + rtt_beta * abs(srtt - sample_rtt)
                                srtt = (1.0 - rtt_alpha) * srtt + rtt_alpha * sample_rtt
                            self._log_event(
                                "RTO_UPDATE",
                                f"endpoint={name}, srtt={srtt:.4f}, rttvar={rttvar:.4f}, rto={current_rto():.4f}, sample={sample_rtt:.4f}")

                        # CUBIC window growth on each newly acked packet.
                        cubic_on_ack(ct)

                    self._log_event("GOT_ACK",
                        f"endpoint={name}, sim_id={p.get('sim_id','')}, ts={ct:.4f}, cwnd={current_wd:.2f}, ssthresh={ssthresh:.2f}")

                elif etype == 'INFLIGHT_RELEASE':
                    inflight -= 1

                elif etype == 'TIMEOUT':
                    if p['delivered'] or p['acked']:
                        continue

                    # CUBIC loss reaction (timeout): multiplicative decrease and epoch reset.
                    old_cwnd = current_wd
                    cubic_w_max = max(current_wd, 1.0)
                    ssthresh = max(cubic_w_max * cubic_beta, 2.0)
                    current_wd = max(float(self.origin_wd), 1.0)
                    cubic_epoch_start = None
                    cubic_origin_point = current_wd
                    cubic_k = 0.0

                    self._log_event("CONGESTION_EVENT", 
                        f"endpoint={name}, timeout, cwnd {old_cwnd:.2f} -> {current_wd:.2f}, ssthresh -> {ssthresh:.2f}")

                    # 重传逻辑
                    if p['is_real']:
                        p['retrans_count'] += 1
                        p['rtt_sample_ok'] = False
                        p['rto_backoff'] = min(p.get('rto_backoff', 0) + 1, 6)
                        with lock:
                            stats['retransmitted_real'] += 1
                            stats['total_retrans_bytes'] += abs(p['length'])
                        self._log_event("TIMEOUT_RETRANS",
                            f"endpoint={name}, sim_id={p['sim_id']}, "
                            f"count={p['retrans_count']}, ts={ct:.4f}")

                        is_lost = rng.random() < self.loss_rate
                        if is_lost:
                            self._log_event("LOST_RETRANS",
                                f"endpoint={name}, sim_id={p['sim_id']}, ts={ct:.4f}")
                            timeout_delay = current_rto() * (2 ** p.get('rto_backoff', 0))
                            heapq.heappush(local_events,
                                (ct + timeout_delay, event_counter, 'TIMEOUT', p))
                            event_counter += 1
                        else:
                            arrival_ts = ct + self.rtt / 2
                            p['last_send_ts'] = ct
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
