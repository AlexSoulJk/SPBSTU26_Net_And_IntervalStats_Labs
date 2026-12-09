"""GBN и Selective Repeat поверх сети; все таймеры используют модельное время."""


class Sender:
    def __init__(self, network, protocol="GBN", window=16, timeout=1.0, limit=None):
        if protocol not in ("GBN", "SR") or type(window) is not int or window < 1:
            raise ValueError("Нужны GBN/SR и положительное целое окно")
        if not 0 < timeout < float("inf") or (limit is not None and (type(limit) is not int or limit < 1)):
            raise ValueError("Некорректный тайм-аут или число блоков")
        self.net, self.protocol, self.window, self.timeout = network, protocol, window, timeout
        self.limit = limit
        self.base = self.next = 0
        self.pending, self.acked, self.tokens = {}, set(), {}
        self.transmissions, self.rtt_samples = {}, []
        self.generation = 0
        self.stats = {"attempts": 0, "retransmissions": 0, "acknowledged": 0}

    def start(self):
        self._fill()

    def _fill(self):
        while self.next < self.base + self.window and (self.limit is None or self.next < self.limit):
            seq = self.next
            self.next += 1
            self.pending[seq] = self.net.time
            self._send(seq, False)
            if self.protocol == "GBN" and seq == self.base:
                self._arm_gbn()

    def _send(self, seq, repeat):
        self.stats["attempts"] += 1
        self.stats["retransmissions"] += int(repeat)
        self.transmissions[seq] = self.transmissions.get(seq, 0) + 1
        self.net.send_packet(self.net.source, self.net.destination, "DATA", (seq, self.pending[seq]), 1064)
        if self.protocol == "SR":
            token = self.tokens.get(seq, 0) + 1
            self.tokens[seq] = token
            self.net.later(self.timeout, self._sr_timeout, seq, token)

    def _arm_gbn(self):
        self.generation += 1
        if self.pending:
            self.net.later(self.timeout, self._gbn_timeout, self.generation)

    def _gbn_timeout(self, generation):
        if generation != self.generation or not self.pending:
            return
        for seq in sorted(self.pending):
            self._send(seq, True)
        self._arm_gbn()

    def _sr_timeout(self, seq, token):
        if seq in self.pending and self.tokens.get(seq) == token:
            self._send(seq, True)

    def receive_ack(self, seq):
        if self.protocol == "GBN":
            if not self.base <= seq < self.next:
                return
            for block in range(self.base, seq + 1):
                self._acknowledge(block)
            self.stats["acknowledged"] += seq + 1 - self.base
            self.base = seq + 1
            self._arm_gbn()
        else:
            if seq not in self.pending:
                return
            self._acknowledge(seq)
            self.tokens.pop(seq, None)
            self.stats["acknowledged"] += 1
            self.acked.add(seq)
            while self.base in self.acked:
                self.acked.remove(self.base)
                self.base += 1
        self._fill()

    def _acknowledge(self, seq):
        if self.transmissions.pop(seq) == 1:
            self.rtt_samples.append((self.net.time, self.net.time - self.pending[seq]))
        del self.pending[seq]


class Receiver:
    def __init__(self, network, protocol, window):
        self.net, self.protocol, self.window = network, protocol, window
        self.next = 0
        self.buffer = {}
        self.deliveries = []

    def _deliver(self, seq, first_sent):
        self.deliveries.append((self.net.time, seq, self.net.time - first_sent))
        self.net.counts["useful_blocks"] += 1

    def receive_data(self, seq, first_sent):
        if self.protocol == "GBN":
            if seq == self.next:
                self._deliver(seq, first_sent)
                self.next += 1
            ack = self.next - 1
        else:
            if seq >= self.next + self.window:
                return
            if seq >= self.next:
                self.buffer.setdefault(seq, first_sent)
                while self.next in self.buffer:
                    self._deliver(self.next, self.buffer.pop(self.next))
                    self.next += 1
            ack = seq
        self.net.send_packet(self.net.destination, self.net.source, "TACK", ack, 64)
