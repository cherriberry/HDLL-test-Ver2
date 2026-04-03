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
    def __init__(
        self,
        loss_rate=0.0,
        rtt=0.1,
        max_inflight=20,
        seed=None,
        debug_log_path=None,
        external_fec_rate=0.0,
        origin_wd=5,
        ssthresh=15,
        min_rto=0.20,
        max_rto=3.00,
        rto_alpha=0.125,
        rto_beta=0.25,
        rto_k=4.0,
        max_retransmissions=12,
        min_cwnd=1.0,
        cubic_beta=0.7,
        cubic_c=0.4,
        cubic_fast_convergence=True
    ):

        self.loss_rate = loss_rate
        self.rtt = rtt
        self.max_inflight = max_inflight 
        self.origin_wd = origin_wd
        self.initial_ssthresh = ssthresh
        self.min_rto = min_rto
        self.max_rto = max_rto
        self.rto_alpha = rto_alpha
        self.rto_beta = rto_beta
        self.rto_k = rto_k
        self.max_retransmissions = max_retransmissions
        self.min_cwnd = min_cwnd
        self.cubic_beta = cubic_beta
        self.cubic_c = cubic_c
        self.cubic_fast_convergence = cubic_fast_convergence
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

    def _initial_rto(self):
        """Initial RTO for an endpoint (seconds)."""
        return min(self.max_rto, max(self.min_rto, 2.0 * self.rtt))

    def _update_rto_estimator(self, srtt, rttvar, rtt_sample):
        """
        Jacobson/Karels RTO estimator.
        Returns updated (srtt, rttvar, rto).
        """
        sample = max(1e-4, float(rtt_sample))
        if srtt is None:
            srtt = sample
            rttvar = sample / 2.0
        else:
            rttvar = (1.0 - self.rto_beta) * rttvar + self.rto_beta * abs(srtt - sample)
            srtt = (1.0 - self.rto_alpha) * srtt + self.rto_alpha * sample

        rto = srtt + self.rto_k * rttvar
        rto = min(self.max_rto, max(self.min_rto, rto))
        return srtt, rttvar, rto

    def _init_cubic_state(self, cwnd):
        cwnd = max(float(cwnd), self.min_cwnd)
        return {
            'epoch_start': None,
            'origin_point': cwnd,
            'k': 0.0,
            'w_max': cwnd,
            'last_w_max': cwnd,
            'tcp_friend_cwnd': cwnd,
        }

    def _cubic_on_ack(self, cwnd, ssthresh, cubic_state, now_ts):
        cwnd = max(float(cwnd), self.min_cwnd)
        ssthresh = max(float(ssthresh), self.min_cwnd)

        if cwnd < ssthresh:
            cwnd = min(float(self.max_inflight), cwnd + 1.0)
            cubic_state['tcp_friend_cwnd'] = max(cubic_state['tcp_friend_cwnd'], cwnd)
            cubic_state['epoch_start'] = None
            return cwnd

        if cubic_state['epoch_start'] is None:
            cubic_state['epoch_start'] = now_ts
            cubic_state['tcp_friend_cwnd'] = cwnd
            if cubic_state['w_max'] <= cwnd:
                cubic_state['k'] = 0.0
                cubic_state['origin_point'] = cwnd
            else:
                cubic_state['origin_point'] = cubic_state['w_max']
                cubic_state['k'] = ((cubic_state['w_max'] - cwnd) / self.cubic_c) ** (1.0 / 3.0)

        elapsed = max(0.0, (now_ts - cubic_state['epoch_start']) + self.rtt)
        target = cubic_state['origin_point'] + self.cubic_c * ((elapsed - cubic_state['k']) ** 3)

        # TCP-friendly fallback keeps growth from stalling too far below Reno.
        alpha = 3.0 * (1.0 - self.cubic_beta) / (1.0 + self.cubic_beta)
        cubic_state['tcp_friend_cwnd'] += alpha / max(cwnd, 1.0)

        if target > cwnd:
            cwnd += max((target - cwnd) / max(cwnd, 1.0), 1.0 / max(cwnd, 1.0))
        else:
            cwnd += 0.2 / max(cwnd, 1.0)

        cwnd = max(cwnd, cubic_state['tcp_friend_cwnd'])
        return min(float(self.max_inflight), max(self.min_cwnd, cwnd))

    def _cubic_on_timeout(self, cwnd, cubic_state):
        cwnd = max(float(cwnd), self.min_cwnd)
        cubic_state['last_w_max'] = cubic_state['w_max']
        if self.cubic_fast_convergence and cwnd < cubic_state['last_w_max']:
            cubic_state['w_max'] = cwnd * (2.0 - self.cubic_beta) / 2.0
        else:
            cubic_state['w_max'] = cwnd

        ssthresh = max(self.min_cwnd, cwnd * self.cubic_beta)
        cubic_state['epoch_start'] = None
        cubic_state['origin_point'] = ssthresh
        cubic_state['k'] = 0.0
        cubic_state['tcp_friend_cwnd'] = max(self.min_cwnd, ssthresh)
        return self.min_cwnd, ssthresh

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
            'lost_real': 0, 'recovered_real': 0, 'retransmitted_real': 0,
            'total_latency': 0.0, 'acks_received' : 0
        }

        client_trace = []   # packets with direction = 1  (Client 鈫?Server)
        server_trace = []   # packets with direction = -1 (Server 鈫?Client)

        for p in trace:
            pkt_info = {
                'original_ts': p[0],
                'length': p[1],
                'metadata': p[2] if len(p) > 2 else {},
                'is_real': self._is_real(p),
                'sim_id': None,
                'retrans_count': 0,
                'delivered': False,
                'acked': False
            }
            if pkt_info['is_real']:
                stats['total_real'] += 1
            else:
                meta = pkt_info['metadata']
                if meta.get('type') == 'FEC':
                    stats['total_fec'] += 1
                else:
                    stats['total_dummy'] += 1

            if pkt_info['length'] > 0:
                client_trace.append(pkt_info)
            else:
                server_trace.append(pkt_info)

        # ---------- Channels (thread-safe) ----------
        # Items: (arrival_ts, tag, pkt)
        # tag = 'DATA' | 'ACK' | 'DONE'
        c2s_channel = queue_module.Queue()   # Client 鈫?Server
        s2c_channel = queue_module.Queue()   # Server 鈫?Client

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

        # 娴佸畬鎴愭椂闂?
        first_real_ts = None
        last_real_ts = None
        for pkt in final_trace:
            if self._is_real(pkt):
                if first_real_ts is None:
                    first_real_ts = pkt[0]
                last_real_ts = pkt[0]
        fct = 0.0 if first_real_ts is None else max(0.0, last_real_ts - first_real_ts)
        
        # 骞冲潎鏃跺欢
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
    #  _endpoint_loop  鈥?runs inside each thread (Client / Server)
    # ------------------------------------------------------------------
    def _endpoint_loop(self, name, my_trace, send_dir,
                       out_channel, in_channel,
                       rng, lock, lost_real_packets, final_trace, stats):
        """
        One endpoint's main loop.
          name       : "Client" / "Server" (for logging)
          my_trace   : packets this endpoint sends (already filtered by direction)
          send_dir   : 1 (Client->Server) or -1 (Server->Client)
          out_channel: queue to put outgoing packets into
          in_channel : queue to read incoming packets from
          rng        : thread-local Random instance
          lock       : threading.Lock for shared state
          lost_real_packets, final_trace, stats : shared state
        """
        recv_dir = -send_dir

        local_events = []
        event_counter = 0
        inflight = 0
        sid_counter = 0
        ct = 0.0
        ti = 0
        current_wd = float(self.origin_wd)
        ssthresh = float(self.initial_ssthresh)
        cubic_state = self._init_cubic_state(current_wd)
        srtt = None
        rttvar = None
        endpoint_rto = self._initial_rto()

        def schedule_timeout(pkt, now_ts):
            nonlocal event_counter
            pkt['timer_seq'] = pkt.get('timer_seq', 0) + 1
            timeout_ts = now_ts + pkt.get('current_rto', endpoint_rto)
            heapq.heappush(local_events, (timeout_ts, event_counter, 'TIMEOUT', (pkt, pkt['timer_seq'])))
            event_counter += 1

        other_done = False
        my_done_sent = False

        while True:
            # ---- Phase 1: drain incoming channel ----
            while True:
                try:
                    arr_ts, tag, pkt = in_channel.get_nowait()
                    if tag == 'DONE':
                        other_done = True
                    elif tag == 'DATA':
                        heapq.heappush(local_events, (arr_ts, event_counter, 'ARRIVAL', pkt))
                        event_counter += 1
                    elif tag == 'ACK':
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

            # ---- Phase 3: termination ----
            if my_done_sent and other_done and not has_events:
                break

            if not has_trace and not has_events:
                try:
                    arr_ts, tag, pkt = in_channel.get(timeout=0.05)
                    if tag == 'DONE':
                        other_done = True
                    elif tag == 'DATA':
                        heapq.heappush(local_events, (arr_ts, event_counter, 'ARRIVAL', pkt))
                        event_counter += 1
                    elif tag == 'ACK':
                        heapq.heappush(local_events, (arr_ts, event_counter, 'GOT_ACK', pkt))
                        event_counter += 1
                except queue_module.Empty:
                    pass
                continue

            # ---- Phase 4: decide send or process event ----
            next_trace_ts = my_trace[ti]['original_ts'] if has_trace else float('inf')
            next_event_ts = local_events[0][0] if has_events else float('inf')
            can_send = has_trace and inflight < current_wd
            if can_send and max(ct, next_trace_ts) > next_event_ts:
                can_send = False

            # ---- Phase 4a: SEND ----
            if can_send:
                pkt_info = my_trace[ti]
                ct = max(ct, pkt_info['original_ts'])

                if pkt_info['is_real'] and pkt_info['sim_id'] is None:
                    sid_counter += 1
                    pkt_info['sim_id'] = sid_counter
                    pkt_info['retrans_count'] = 0

                inflight += 1
                ti += 1

                pkt_type = "REAL" if pkt_info['is_real'] else pkt_info['metadata'].get('type', 'DUMMY')
                self._log_event(
                    "PACKET_SEND",
                    f"endpoint={name}, type={pkt_type}, dir={send_dir}, ts={ct:.4f}, sim_id={pkt_info.get('sim_id','')}"
                )

                if pkt_info['is_real']:
                    pkt_info['last_tx_ts'] = ct
                    pkt_info['current_rto'] = pkt_info.get('current_rto', endpoint_rto)
                    # Arm timer for all real packets (sender does not know delivery instantly).
                    schedule_timeout(pkt_info, ct)

                is_lost = rng.random() < self.loss_rate
                if is_lost:
                    if pkt_info['is_real']:
                        if pkt_info['retrans_count'] == 0:
                            with lock:
                                stats['lost_real'] += 1
                        with lock:
                            lost_real_packets[send_dir][pkt_info['sim_id']] = pkt_info
                        self._log_event("LOST_REAL", f"endpoint={name}, sim_id={pkt_info['sim_id']}, ts={ct:.4f}")
                    else:
                        self._log_event("LOST_FEC_DUMMY", f"endpoint={name}, ts={ct:.4f}")
                        heapq.heappush(local_events, (ct + self.rtt, event_counter, 'INFLIGHT_RELEASE', None))
                        event_counter += 1
                else:
                    arrival_ts = ct + self.rtt / 2
                    out_channel.put((arrival_ts, 'DATA', pkt_info))

            # ---- Phase 4b: process local event ----
            elif has_events:
                ts, _, etype, p = heapq.heappop(local_events)
                ct = ts

                if etype == 'ARRIVAL':
                    with lock:
                        final_trace.append([ct, p['length'], p['metadata']])

                    pkt_type = "REAL" if p['is_real'] else p['metadata'].get('type', 'DUMMY')
                    self._log_event(
                        "PACKET_ARRIVAL",
                        f"endpoint={name}, type={pkt_type}, dir={recv_dir}, ts={ct:.4f}, sim_id={p.get('sim_id','')}"
                    )

                    if p['is_real']:
                        with lock:
                            if p['sim_id'] in lost_real_packets[recv_dir]:
                                del lost_real_packets[recv_dir][p['sim_id']]
                                self._remove_recovered_id_from_equations(recv_dir, p['sim_id'])
                                self._log_event("RETRANS_ARRIVED", f"endpoint={name}, sim_id={p['sim_id']}, ts={ct:.4f}")

                        if not p['delivered']:
                            p['delivered'] = True
                            latency = ct - p['original_ts']
                            with lock:
                                stats['total_latency'] += latency
                    else:
                        with lock:
                            recovered_pkts = self._process_fec(p, lost_real_packets)
                        for rec_p in recovered_pkts:
                            with lock:
                                final_trace.append([ct, rec_p['length'], rec_p['metadata']])
                                stats['recovered_real'] += 1
                                stats['total_latency'] += ct - rec_p['original_ts']
                            self._log_event("RECOVERED", f"endpoint={name}, sim_id={rec_p['sim_id']}, ts={ct:.4f}")
                            ack_ts = ct + self.rtt / 2
                            out_channel.put((ack_ts, 'ACK', rec_p))

                    ack_ts = ct + self.rtt / 2
                    out_channel.put((ack_ts, 'ACK', p))

                elif etype == 'GOT_ACK':
                    if p and not p['acked']:
                        p['acked'] = True
                        p['timer_seq'] = p.get('timer_seq', 0) + 1
                        inflight -= 1

                        if p.get('is_real'):
                            # Karn's algorithm: ignore RTT samples from retransmitted packets.
                            if p.get('retrans_count', 0) == 0 and p.get('last_tx_ts') is not None:
                                rtt_sample = ct - p['last_tx_ts']
                                srtt, rttvar, endpoint_rto = self._update_rto_estimator(srtt, rttvar, rtt_sample)
                            p['current_rto'] = endpoint_rto

                    previous_cwnd = current_wd
                    current_wd = self._cubic_on_ack(current_wd, ssthresh, cubic_state, ct)
                    if previous_cwnd >= self.max_inflight and current_wd >= self.max_inflight:
                        self._log_event("GOT_ACK", f"endpoint={name}, reach_max_inflight={self.max_inflight}, cwnd={current_wd:.2f}")
                    self._log_event(
                        "GOT_ACK",
                        f"endpoint={name}, sim_id={p.get('sim_id','')}, ts={ct:.4f}, cwnd={current_wd:.2f}, ssthresh={ssthresh:.2f}, cubic_wmax={cubic_state['w_max']:.2f}, rto={endpoint_rto:.3f}"
                    )

                elif etype == 'INFLIGHT_RELEASE':
                    inflight -= 1

                elif etype == 'TIMEOUT':
                    p, timer_seq = p
                    if timer_seq != p.get('timer_seq'):
                        # stale timer
                        continue

                    if p['delivered'] or p['acked']:
                        continue

                    old_cwnd = current_wd
                    current_wd, ssthresh = self._cubic_on_timeout(current_wd, cubic_state)
                    self._log_event(
                        "CONGESTION_EVENT",
                        f"endpoint={name}, timeout, cwnd {old_cwnd:.2f} -> {current_wd:.2f}, ssthresh -> {ssthresh:.2f}, cubic_wmax={cubic_state['w_max']:.2f}"
                    )

                    if p['is_real']:
                        if p.get('retrans_count', 0) >= self.max_retransmissions:
                            p['acked'] = True
                            inflight = max(0, inflight - 1)
                            with lock:
                                if p.get('sim_id') in lost_real_packets[send_dir]:
                                    del lost_real_packets[send_dir][p['sim_id']]
                            self._log_event(
                                "RETRANS_ABORT",
                                f"endpoint={name}, sim_id={p.get('sim_id','')}, max_retx={self.max_retransmissions}, ts={ct:.4f}"
                            )
                            continue

                        p['retrans_count'] += 1
                        with lock:
                            stats['retransmitted_real'] += 1
                            lost_real_packets[send_dir][p['sim_id']] = p

                        self._log_event(
                            "TIMEOUT_RETRANS",
                            f"endpoint={name}, sim_id={p['sim_id']}, count={p['retrans_count']}, ts={ct:.4f}"
                        )

                        # exponential backoff
                        current_rto = p.get('current_rto', endpoint_rto)
                        p['current_rto'] = min(self.max_rto, max(self.min_rto, current_rto * 2.0))
                        p['last_tx_ts'] = ct

                        is_lost = rng.random() < self.loss_rate
                        if is_lost:
                            self._log_event("LOST_RETRANS", f"endpoint={name}, sim_id={p['sim_id']}, ts={ct:.4f}")
                        else:
                            arrival_ts = ct + self.rtt / 2
                            out_channel.put((arrival_ts, 'DATA', p))

                        schedule_timeout(p, ct)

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
