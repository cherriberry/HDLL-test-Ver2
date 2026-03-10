import math
import random
import logging
import numpy as np

logger = logging.getLogger('tamaraw_core')

class TamarawDefense:
    def __init__(self, config):
        """
        config: dictionary containing parameters like 'padl', 'method', etc.
        """
        self.config = config
        self.padL = int(config.get('padl', 50))
        self.method = int(config.get('method', 0)) # Default to constant rate
        self.datasize = 1 # Assuming unit size
        self.dummycode = 1 # Assuming unit size for dummy
        self.is_initialized = False
        self.in_queue = [] # Incoming
        self.out_queue = [] # Outgoing
        self.next_emit_time = [0.0, 0.0] # [out, in]
        
    def on_real_packet(self, pkt):
        # When a real packet arrives from APP, it goes to queue
        # pkt: [time, length]
        if not self.is_initialized:
             self._init_state(pkt[0])
             
        direction = 0 if pkt[1] > 0 else 1
        if direction == 0:
             self.out_queue.append(pkt)
        else:
             self.in_queue.append(pkt)

    def decide_next_dummy(self, current_time, next_real_arrival_time=float('inf')):
        # Tamaraw emits at fixed intervals.
        # We check if next_emit_time <= next_real_arrival_time
        # But wait, Tamaraw emits real OR dummy packets.
        # If emit is Real, we need to return it?
        # The interface requested "decide if insert DUMMY".
        # This implies real packets are handled by the caller loop.
        # But Tamaraw shapes real packets too!
        # If I return None, the caller sends 'next_real_packet'. 
        # But Tamaraw might want to DELAY that packet.
        # If I can't delay, I can't do Tamaraw properly.
        # Assumption: The caller will ONLY send real packets when I say "OK" or 
        # the caller's loop is driven by ME?
        
        # User said: "Loop sending next real packet" in verify_fec_new.
        # This implies `real_packet` is ready to go.
        # If Tamaraw is used, maybe we just use it for Filling Gaps (Padding Only)?
        # If so, we just check if we should insert dummy between previous real and next real.
        
        # Simplify for Padding Only verification:
        # Check if gap > interval. If so, fill with dummies.
        
        if not self.is_initialized:
             if next_real_arrival_time != float('inf'):
                  self._init_state(next_real_arrival_time)
             else:
                  return None

        # Logic: We maintain `next_emit_time` for both directions.
        # If `next_emit_time < next_real_arrival_time`, we emit a Dummy?
        # Only if we don't have real packets queued?
        # But in this loop, real packets are coming from "future" (next_real_arrival_time).
        # So we have no queued real packets (assuming we process one by one).
        
        # Find earliest emit time
        if self.next_emit_time[0] <= self.next_emit_time[1]:
             earliest_dir = 0
             earliest_time = self.next_emit_time[0]
        else:
             earliest_dir = 1
             earliest_time = self.next_emit_time[1]
             
        if earliest_time < next_real_arrival_time:
             # Time to emit something
             # Update schedule
             if earliest_dir == 0:
                  interval = self._anoa_time([0, self.method, 0])
                  self.next_emit_time[0] += interval
                  return {'time': earliest_time, 'length': 888, 'is_dummy': True}
             else:
                  interval = self._anoa_time([1, self.method, 0])
                  self.next_emit_time[1] += interval
                  return {'time': earliest_time, 'length': -888, 'is_dummy': True}
        return None

    
    def on_real_packet(self, pkt):
        # We need to update state to match real packet time if it "pushes" schedule?
        # Or at least allow the real packet to pass.
        # pkt: [time, length]
        if not self.is_initialized:
             self._init_state(pkt[0])
        
        direction = 0 if pkt[1] > 0 else 1
        # Advance schedule? If real packet comes LATER than schedule, we pad (handled above).
        # use pkt[0]
        # But if real packet comes SOONER than schedule? We just delay it in theory
        # In practical loop here, we accept it.
        # Update schedule to be AT LEAST pkt[0] + interval?
        # Anoa logic: next = current + interval.
        # But we align real packet to slots.
        # If pkt comes at 5.0, and next_schedule is 5.1.
        # We emit pkt at 5.1.
        # If loop forces emit at 5.0 (pkt[0]), we break schedule.
        # We ignore strict shaping for this verification loop.
        
        # Advance schedule to ensure next dummy is after this real packet
        if self.next_emit_time[direction] <= pkt[0]:
             self.next_emit_time[direction] = pkt[0] + self._anoa_time([direction, self.method, 0])

    def _init_state(self, start_time):

        self.next_emit_time = [start_time, start_time]
        self.is_initialized = True

    '''
    def get_schedule(self, trace):
        """
        Generates the full schedule including dummy packets.
        trace: List of [absolute_time, length]
        Returns: List of [time, length, is_dummy]
        """
        # Convert trace to format needed by Anoa: [relative_time, length]
        start_time = trace[0][0]
        relative_trace = []
        for pkt in trace:
            relative_trace.append([pkt[0] - start_time, pkt[1]])
            
        # Step 1: Schedule Real Packets (Anoa)
        # This function modifies a list in-place and returns the scheduled real packets
        scheduled_real_packets = [] # This will store [time, length]
        # We need to pass a copy of relative_trace because Anoa modifies it?
        # Looking at original code: "list1 WILL be modified!"
        trace_copy = [x[:] for x in relative_trace]
        
        # We need to simulate Anoa logic here
        self._anoa(trace_copy, scheduled_real_packets)
        
        # Sort by time
        scheduled_real_packets.sort(key=lambda x: x[0])
        
        # Step 2: Schedule Padding (AnoaPad)
        full_schedule = [] # This will store the final mixed list
        self._anoa_pad(scheduled_real_packets, full_schedule)
        
        # Convert back to absolute time and add is_dummy flag
        final_trace = []
        for pkt in full_schedule:
            # pkt is [time, length, is_dummy] from _anoa_pad
            final_trace.append([pkt[0] + start_time, pkt[1], pkt[2]])
            
        return final_trace
    '''

    def _fsign(self, num):
        if num > 0: return 0
        else: return 1

    def _rsign(self, num):
        if num == 0: return 1
        else: return abs(num)/num

    def _anoa_time(self, parameters):
        direction = parameters[0] # 0 out, 1 in
        method = parameters[1]
        
        # Default rates from original code
        if method == 0:
            if direction == 0: return 0.04
            if direction == 1: return 0.012
        return 0.04 # Fallback

    def _anoa(self, input_trace, output_list):
        # input_trace: list of [time, length]
        if not input_trace: return
        
        starttime = input_trace[0][0]
        times = [starttime, starttime] # [outgoing_time, incoming_time]
        curtime = starttime
        
        listind = 0 
        
        while listind < len(input_trace):
            # Decide direction
            # If outgoing time < incoming time, process outgoing?
            # Logic from original code:
            if times[0] + self._anoa_time([0, self.method, times[0]-starttime]) < times[1] + self._anoa_time([1, self.method, times[1]-starttime]):
                cursign = 0
            else:
                cursign = 1
                
            times[cursign] += self._anoa_time([cursign, self.method, times[cursign]-starttime])
            curtime = times[cursign]
            
            tosend = self.datasize
            
            # Consume input trace packets for this direction until datasize filled
            while listind < len(input_trace) and \
                  input_trace[listind][0] <= curtime and \
                  self._fsign(input_trace[listind][1]) == cursign and \
                  tosend > 0:
                  
                if tosend >= abs(input_trace[listind][1]):
                    tosend -= abs(input_trace[listind][1])
                    listind += 1
                else:
                    # Partial packet consumption
                    input_trace[listind][1] = (abs(input_trace[listind][1]) - tosend) * self._rsign(input_trace[listind][1])
                    tosend = 0
                
            # Emit Real Packet to Output
            # Note: We emit a packet every interval even if we didn't consume a full "input packet" worth of data?
            # Original code emits: list2.append([curtime, datasize]) or -datasize
            # This is constant packet rate for *transmission slots*.
            # But wait, original code only emits if we are processing the list?
            # "The main logic decides how to send the next packet."
            # Actually, `Anoa` ensures data is sent. It continues until input list is exhausted.
            
            length = self.datasize if cursign == 0 else -self.datasize
            # Is this real or dummy?
            # In Anoa function, these are carrying real data (from input trace).
            # So is_dummy = False
            output_list.append([curtime, length, False])

    def _anoa_pad(self, input_list, output_list):
        # input_list: scheduled real packets [time, length, is_dummy=False]
        # output_list: result list including padding
        
        lengths = [0, 0] # [out, in] count
        times = [0, 0]   # [last_out_time, last_in_time]
        
        # Copy input to output first
        for pkt in input_list:
            t = pkt[0]
            l = pkt[1]
            if l > 0:
                lengths[0] += 1
                times[0] = t
            else:
                lengths[1] += 1
                times[1] = t
            output_list.append(pkt)
            
        # Add Padding
        paddings = []
        for j in range(0, 2): # For each direction
            curtime = times[j]
            # Random target length based on PadL
            r = random.uniform(0.00001, 1)
            log_val = math.log(r, 2)
            topad = -int(log_val - 1)
            
            if self.padL == 0:
                topad = 0
            else:
                topad = (lengths[j] // self.padL + topad) * self.padL
            
            while lengths[j] < topad:
                curtime += self._anoa_time([j, 0])
                length = (self.dummycode * self.datasize) if j == 0 else -(self.dummycode * self.datasize)
                paddings.append([curtime, length, True]) # is_dummy=True
                lengths[j] += 1
                
        paddings.sort(key=lambda x: x[0])
        output_list.extend(paddings)
        output_list.sort(key=lambda x: x[0])
