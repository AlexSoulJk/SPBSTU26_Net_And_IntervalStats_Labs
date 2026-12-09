"""Событийная сеть: локальные LSDB, полнодуплексные каналы и конечные очереди."""

import heapq
import itertools
import math
import random
from collections import Counter, deque
from dataclasses import dataclass, field


@dataclass
class Link:
    u: int
    v: int
    cost: float = 1.0
    delay: float = 0.05
    up: bool = True
    epoch: int = 0
    rate: float = 1_000_000
    directions: dict = field(default_factory=dict)
    flying: dict = field(default_factory=dict)


@dataclass(frozen=True)
class LSA:
    origin: int
    sequence: int
    links: tuple


@dataclass(frozen=True)
class Route:
    next_hop: int
    cost: float


@dataclass
class DataPacket:
    packet_id: int
    source: int
    destination: int
    created: float
    ttl: int
    message: object = None
    size: int = 1064
    kind: str = "DATA"
    path: list = field(default_factory=list)
    cost: float = 0.0
    status: str = "pending"


class Router:
    """Знает только свои интерфейсы; доступа к физическому графу не имеет."""

    def __init__(self, router_id, interfaces, clock, later, send, log, finish,
                 hello_interval, dead_interval, retransmit_interval):
        self.router_id = router_id
        self.interfaces = dict(interfaces)
        self.clock, self.later, self.send = clock, later, send
        self.log, self.finish = log, finish
        self.hello_interval = hello_interval
        self.dead_interval = dead_interval
        self.retransmit_interval = retransmit_interval
        self.last_seen = {peer: -math.inf for peer in interfaces}
        self.active = set()
        self.sequence = 0
        self.lsdb = {router_id: LSA(router_id, 0, ())}
        self.routes = {router_id: Route(router_id, 0.0)}
        self.pending = {}
        self.spf_runs = 0

    def start(self):
        self._hello()

    def _hello(self):
        heard = tuple(peer for peer, stamp in self.last_seen.items()
                      if self.clock() - stamp < self.dead_interval)
        for peer in sorted(self.interfaces):
            self.send(self.router_id, peer, "HELLO", heard)
        self.later(self.hello_interval, self._hello)

    def receive(self, peer, kind, payload):
        if kind == "DATA":
            self._forward(payload)
        elif kind == "HELLO":
            stamp = self.clock()
            self.last_seen[peer] = stamp
            self.later(self.dead_interval, self._expire, peer, stamp)
            self._adjacency(peer, self.router_id in payload)
        elif peer in self.active and kind == "UPDATE":
            lsa = payload
            self.send(self.router_id, peer, "ACK", (lsa.origin, lsa.sequence))
            known = self.lsdb.get(lsa.origin)
            if known is None or lsa.sequence > known.sequence:
                self.lsdb[lsa.origin] = lsa
                self.log("lsa", router=self.router_id, origin=lsa.origin, sequence=lsa.sequence)
                self._spf()
                for neighbor in sorted(self.active - {peer}):
                    self._update(neighbor, lsa)
        elif kind == "ACK":
            origin, sequence = payload
            waiting = self.pending.get((peer, origin))
            if waiting is not None and waiting.sequence == sequence:
                del self.pending[peer, origin]

    def _expire(self, peer, stamp):
        if self.last_seen[peer] == stamp:
            self.last_seen[peer] = -math.inf
            self._adjacency(peer, False)

    def _adjacency(self, peer, up):
        if up == (peer in self.active):
            return
        if up:
            self.active.add(peer)
        else:
            self.active.remove(peer)
            self.pending = {key: lsa for key, lsa in self.pending.items() if key[0] != peer}
        self.log("neighbor_up" if up else "neighbor_down", router=self.router_id, peer=peer)
        self.sequence += 1
        own = LSA(self.router_id, self.sequence,
                  tuple((v, self.interfaces[v]) for v in sorted(self.active)))
        self.lsdb[self.router_id] = own
        self._spf()
        for neighbor in sorted(self.active):
            self._update(neighbor, own)
        if up:
            # Упрощённая синхронизация LSDB после установления соседства.
            for origin in sorted(self.lsdb):
                self._update(peer, self.lsdb[origin])

    def _update(self, peer, lsa):
        previous = self.pending.get((peer, lsa.origin))
        if previous is not None and previous.sequence >= lsa.sequence:
            return
        self.pending[peer, lsa.origin] = lsa
        self.send(self.router_id, peer, "UPDATE", lsa)
        self.later(self.retransmit_interval, self._retry, peer, lsa.origin, lsa.sequence)

    def _retry(self, peer, origin, sequence):
        lsa = self.pending.get((peer, origin))
        if peer in self.active and lsa is not None and lsa.sequence == sequence:
            self.send(self.router_id, peer, "UPDATE", lsa)
            self.later(self.retransmit_interval, self._retry, peer, origin, sequence)

    def _spf(self):
        # Ребро допустимо, только если оба конца объявляют соседство.
        graph = {origin: dict(lsa.links) for origin, lsa in self.lsdb.items()}
        best = {self.router_id: (0.0, self.router_id)}
        queue = [(0.0, self.router_id, self.router_id)]
        while queue:
            distance, first, node = heapq.heappop(queue)
            if best[node] != (distance, first):
                continue
            for neighbor, cost in sorted(graph.get(node, {}).items()):
                if node not in graph.get(neighbor, {}):
                    continue
                hop = neighbor if node == self.router_id else first
                candidate = (distance + cost, hop)
                if candidate < best.get(neighbor, (math.inf, math.inf)):
                    best[neighbor] = candidate
                    heapq.heappush(queue, (*candidate, neighbor))
        routes = {node: Route(hop, distance) for node, (distance, hop) in best.items()}
        self.spf_runs += 1
        if routes != self.routes:
            self.routes = routes
            self.log("routes", router=self.router_id)

    def _forward(self, packet):
        packet.path.append(self.router_id)
        if packet.destination == self.router_id:
            self.finish(packet, "delivered")
        elif packet.ttl <= 0:
            self.finish(packet, "ttl")
        elif packet.destination not in self.routes:
            self.finish(packet, "no_route")
        else:
            packet.ttl -= 1
            self.send(self.router_id, self.routes[packet.destination].next_hop, "DATA", packet)


def network_links():
    groups = [(0, 1, 2, 3), (4, 5, 6, 7), (8, 9, 10, 11)]
    links = []
    for index, (a, b, c, d) in enumerate(groups):
        diagonal = (a, d) if index == 1 else (b, c)
        links.extend(Link(u, v, 1, .01) for u, v in [(a, b), (a, c), (b, d), (c, d), diagonal])
    links.extend(Link(u, v, 2, .02, rate=512_000)
                 for u, v in [(1, 4), (3, 6), (1, 7), (5, 8), (7, 10), (6, 9)])
    links.append(Link(3, 10, 6, .04, rate=256_000))
    return links


def failure_schedule(links, start, end, rate, repair_time, seed):
    if not math.isfinite(rate) or rate < 0 or not math.isfinite(repair_time) or repair_time <= 0:
        raise ValueError("Некорректные параметры отказов")
    if rate == 0:
        return []
    events = []
    for u, v in sorted(links):
        rng = random.Random(f"{seed}:{u}:{v}")
        when, up = start + rng.expovariate(rate), False
        while when < end:
            events.append((when, u, v, up))
            when += rng.expovariate(1 / repair_time if not up else rate)
            up = not up
    return sorted(events)


class Simulation:
    def __init__(self, links=None, node_count=12, source=0, destination=11, queue_limit=64,
                 hello_interval=1., dead_interval=4., retransmit_interval=.5, trace=False):
        if type(queue_limit) is not int or queue_limit < 1:
            raise ValueError("Очередь должна иметь положительный целый предел")
        if not (0 < hello_interval < dead_interval < math.inf and 0 < retransmit_interval < math.inf):
            raise ValueError("Некорректные таймеры маршрутизации")
        if node_count < 2 or source == destination or not {source, destination} <= set(range(node_count)):
            raise ValueError("Некорректные узлы потока")
        self.node_count, self.source, self.destination = node_count, source, destination
        self.time, self.queue_limit, self.trace = 0., queue_limit, trace
        self.events, self.serial, self.packet_ids, self.entry_ids = [], itertools.count(), itertools.count(), itertools.count()
        self.counts, self.log = Counter(), []
        self.changes, self.observations = [], []
        self.dirty = False
        self._oracle_cache = None
        self.sender = self.receiver = None
        self.links = {}
        for link in network_links() if links is None else links:
            key = tuple(sorted((link.u, link.v)))
            if (key in self.links or link.u == link.v or not set(key) <= set(range(node_count))
                    or any(not math.isfinite(x) or x <= 0 for x in (link.cost, link.delay, link.rate))):
                raise ValueError("Некорректный канал")
            link.directions = {link.u: {"queue": deque(), "active": None},
                               link.v: {"queue": deque(), "active": None}}
            link.flying = {}
            self.links[key] = link
        self.routers = {}
        for node in range(node_count):
            interfaces = {link.v if node == link.u else link.u: link.cost
                          for link in self.links.values() if node in (link.u, link.v)}
            self.routers[node] = Router(node, interfaces, lambda: self.time, self.later,
                                        self.transmit, self.record, self.finish,
                                        hello_interval, dead_interval, retransmit_interval)
        self.observe()
        for router in self.routers.values():
            self.at(0., router.start)

    def at(self, when, callback, *args):
        if not math.isfinite(when) or when < self.time:
            raise ValueError("Некорректное время события")
        heapq.heappush(self.events, (when, next(self.serial), callback, args))

    def later(self, delay, callback, *args):
        self.at(self.time + delay, callback, *args)

    def run(self, until):
        if not math.isfinite(until) or until < self.time:
            raise ValueError("Некорректный конец окна")
        while self.events and self.events[0][0] <= until:
            self.time = self.events[0][0]
            while self.events and self.events[0][0] == self.time:
                _, _, callback, args = heapq.heappop(self.events)
                callback(*args)
            if self.dirty:
                self.observe()
        self.time = until

    def record(self, kind, **fields):
        if kind == "routes":
            self.dirty = True
        if self.trace:
            self.log.append(dict(time=self.time, kind=kind, **fields))

    @staticmethod
    def message_size(kind, payload):
        if kind == "DATA":
            return payload.size
        if kind == "HELLO":
            return 32 + 4 * len(payload)
        return 32 + 12 * len(payload.links) if kind == "UPDATE" else 32

    def transmit(self, source, destination, kind, payload):
        link = self.links[tuple(sorted((source, destination)))]
        label = payload.kind if kind == "DATA" else kind
        entry = dict(id=next(self.entry_ids), source=source, destination=destination, kind=kind,
                     payload=payload, label=label, size=self.message_size(kind, payload))
        self.counts[f"attempt_{label}"] += 1
        direction = link.directions[source]
        if not link.up:
            self._discard(entry, "link_down")
        elif direction["active"] is not None and len(direction["queue"]) >= self.queue_limit:
            self._discard(entry, "queue_full")
        else:
            direction["queue"].append(entry)
            self._start(link, source)

    def _start(self, link, source):
        direction = link.directions[source]
        if direction["active"] is not None or not direction["queue"] or not link.up:
            return
        entry = direction["queue"].popleft()
        direction["active"] = entry
        self.counts[f"sent_{entry['label']}"] += 1
        self.counts[f"bytes_{entry['label']}"] += entry["size"]
        self.later(8 * entry["size"] / link.rate, self._serialized, link, source, link.epoch, entry)

    def _serialized(self, link, source, epoch, entry):
        direction = link.directions[source]
        if epoch != link.epoch or direction["active"] is not entry:
            return
        direction["active"] = None
        link.flying[entry["id"]] = entry
        self.later(link.delay, self._arrive, link, epoch, entry)
        self._start(link, source)

    def _arrive(self, link, epoch, entry):
        if epoch != link.epoch or entry["id"] not in link.flying:
            return
        del link.flying[entry["id"]]
        self.counts[f"received_{entry['label']}"] += 1
        if entry["kind"] == "DATA":
            entry["payload"].cost += link.cost
        self.routers[entry["destination"]].receive(entry["source"], entry["kind"], entry["payload"])

    def _discard(self, entry, reason):
        self.counts[f"drop_{entry['label']}_{reason}"] += 1
        if entry["kind"] == "DATA":
            # Потеря на канале уже посчитана выше.
            entry["payload"].status = reason

    def set_link(self, u, v, up):
        link = self.links[tuple(sorted((u, v)))]
        if link.up == up:
            return
        link.up, link.epoch = bool(up), link.epoch + 1
        if not up:
            for direction in link.directions.values():
                if direction["active"] is not None:
                    self._discard(direction["active"], "link_down")
                    direction["active"] = None
                while direction["queue"]:
                    self._discard(direction["queue"].popleft(), "link_down")
            for entry in link.flying.values():
                self._discard(entry, "link_down")
            link.flying.clear()
        self.changes.append(dict(time=self.time, u=u, v=v, up=bool(up)))
        self.record("link", u=u, v=v, up=bool(up))
        self._oracle_cache, self.dirty = None, True

    def send_packet(self, source, destination, kind, message, size):
        packet = DataPacket(next(self.packet_ids), source, destination, self.time,
                            2 * self.node_count, message, size, kind)
        self.counts[f"generated_{kind}"] += 1
        self.routers[source].receive(source, "DATA", packet)
        return packet

    def finish(self, packet, status):
        if packet.status != "pending":
            return
        packet.status = status
        self.counts[f"delivered_{packet.kind}" if status == "delivered" else f"drop_{packet.kind}_{status}"] += 1
        if status != "delivered":
            return
        if self.trace:
            self.log.append(dict(time=self.time, kind=packet.kind, path="-".join(chr(65+n) for n in packet.path),
                                 sequence=packet.message[0] if packet.kind == "DATA" else packet.message))
        if packet.kind == "DATA" and self.receiver is not None:
            self.receiver.receive_data(*packet.message)
        elif packet.kind == "TACK" and self.sender is not None:
            self.sender.receive_ack(packet.message)

    def oracle(self):
        if self._oracle_cache is None:
            n = self.node_count
            dist = [[0. if u == v else math.inf for v in range(n)] for u in range(n)]
            for link in self.links.values():
                if link.up:
                    dist[link.u][link.v] = dist[link.v][link.u] = link.cost
            for k in range(n):
                for u in range(n):
                    for v in range(n):
                        dist[u][v] = min(dist[u][v], dist[u][k] + dist[k][v])
            self._oracle_cache = dist
        return self._oracle_cache

    def current_path(self, source, destination):
        path, cost = [source], 0.
        while path[-1] != destination:
            route = self.routers[path[-1]].routes.get(destination)
            if route is None or route.next_hop in path:
                return None, None
            link = self.links.get(tuple(sorted((path[-1], route.next_hop))))
            if link is None or not link.up:
                return None, None
            cost += link.cost
            path.append(route.next_hop)
        return path, cost

    def observe(self):
        self.dirty = False
        dist = self.oracle()
        correct = True
        for u in range(self.node_count):
            for v in range(self.node_count):
                route = self.routers[u].routes.get(v)
                if math.isfinite(dist[u][v]):
                    if route is None or not math.isclose(route.cost, dist[u][v]):
                        correct = False
                        break
                    _, cost = self.current_path(u, v)
                    if cost is None or not math.isclose(cost, dist[u][v]):
                        correct = False
                        break
                elif route is not None:
                    correct = False
                    break
            if not correct:
                break
        path, cost = self.current_path(self.source, self.destination)
        back, _ = self.current_path(self.destination, self.source)
        down = sum(not link.up for link in self.links.values())
        row = dict(time=self.time, correct=int(correct), ready=int(path is not None and back is not None),
                   physical=int(math.isfinite(dist[self.source][self.destination])), down=down,
                   down0=int(down == 0), down1=int(down == 1), down2plus=int(down >= 2),
                   path="-".join(chr(65+n) for n in path) if path else "", cost=cost)
        if self.observations and self.observations[-1]["time"] == self.time:
            self.observations[-1] = row
        elif not self.observations or any(row[k] != self.observations[-1][k] for k in row if k != "time"):
            self.observations.append(row)

    def settle(self, duration=20.):
        self.run(self.time + duration)
        if self.dirty:
            self.observe()
        if not self.observations[-1]["correct"]:
            raise RuntimeError("Начальная маршрутизация не сошлась")


