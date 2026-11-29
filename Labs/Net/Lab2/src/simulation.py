"""Однообластная модель OSPF: локальные LSDB и модельное время."""

import heapq
import itertools
import math
from collections import Counter
from dataclasses import dataclass, field


@dataclass
class Link:
    u: int
    v: int
    cost: float = 1.0
    delay: float = 0.05
    up: bool = True
    epoch: int = 0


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
    path: list = field(default_factory=list)
    cost: float = 0.0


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


def topology_edges(topology, node_count):
    if type(node_count) is not int or node_count < 2:
        raise ValueError("Нужно как минимум два маршрутизатора")
    if topology == "line":
        return [(i, i + 1) for i in range(node_count - 1)]
    if topology == "ring" and node_count >= 3:
        return [(i, i + 1) for i in range(node_count - 1)] + [(0, node_count - 1)]
    if topology == "star":
        return [(0, i) for i in range(1, node_count)]
    raise ValueError("Допустимы line, ring (не менее трёх узлов), star")


class Simulation:
    def __init__(self, topology="ring", node_count=8, link_cost=1.0, link_delay=0.05,
                 hello_interval=1.0, dead_interval=4.0, retransmit_interval=0.5,
                 edge_costs=None, trace=False, max_events=2_000_000):
        for name, value in (("link_cost", link_cost), ("link_delay", link_delay),
                            ("hello_interval", hello_interval), ("dead_interval", dead_interval),
                            ("retransmit_interval", retransmit_interval)):
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} должен быть конечным положительным числом")
        if dead_interval <= hello_interval:
            raise ValueError("dead_interval должен превышать hello_interval")
        if type(max_events) is not int or max_events < 1:
            raise ValueError("max_events должен быть положительным целым")
        self.node_count, self.topology = node_count, topology
        self.time = 0.0
        self.events, self.serial = [], itertools.count()
        self.trace, self.max_events, self.processed = trace, max_events, 0
        self.log, self.neighbor_events, self.changes, self.observations = [], [], [], []
        self.counts = Counter()
        self._observation_dirty = False
        self.packets, self.results = {}, {}
        self.links = {edge: Link(*edge, link_cost, link_delay)
                      for edge in topology_edges(topology, node_count)}
        for edge, cost in (edge_costs or {}).items():
            key = tuple(sorted(edge))
            if key not in self.links or not math.isfinite(cost) or cost <= 0:
                raise ValueError("Некорректное ребро или стоимость")
            self.links[key].cost = cost
        self._oracle_cache = None
        self.routers = {}
        for node in range(node_count):
            interfaces = {link.v if link.u == node else link.u: link.cost
                          for link in self.links.values() if node in (link.u, link.v)}
            self.routers[node] = Router(node, interfaces, lambda: self.time, self.later,
                                        self.transmit, self.record, self.finish,
                                        hello_interval, dead_interval, retransmit_interval)
        self.observe()
        for router in self.routers.values():
            self.at(0.0, router.start)

    def at(self, when, callback, *args):
        if not math.isfinite(when) or when < self.time:
            raise ValueError("Событие нельзя запланировать в прошлом")
        heapq.heappush(self.events, (when, next(self.serial), callback, args))

    def later(self, delay, callback, *args):
        self.at(self.time + delay, callback, *args)

    def run(self, until):
        if not math.isfinite(until) or until < self.time:
            raise ValueError("Некорректный предел модельного времени")
        while self.events and self.events[0][0] <= until:
            self.time = self.events[0][0]
            while self.events and self.events[0][0] == self.time:
                _, _, callback, args = heapq.heappop(self.events)
                self.processed += 1
                if self.processed > self.max_events:
                    raise RuntimeError("Превышен предел числа событий")
                callback(*args)
            # Промежуточные состояния одного момента не имеют длительности.
            if self._observation_dirty:
                self.observe()
        self.time = until

    def record(self, kind, **fields):
        row = {"time": self.time, "kind": kind, **fields}
        if self.trace:
            self.log.append(row)
        if kind in ("neighbor_down", "neighbor_up"):
            self.neighbor_events.append(row)
        if kind == "routes":
            self._observation_dirty = True

    def transmit(self, source, destination, kind, payload):
        link = self.links[tuple(sorted((source, destination)))]
        self.counts[f"attempt_{kind}"] += 1
        if not link.up:
            self.counts[f"drop_{kind}"] += 1
            if kind == "DATA":
                self.finish(payload, "link_down")
            return
        self.counts[f"sent_{kind}"] += 1
        self.later(link.delay, self._deliver, link, link.epoch, source, destination, kind, payload)

    def _deliver(self, link, epoch, source, destination, kind, payload):
        if not link.up or link.epoch != epoch:
            self.counts[f"drop_{kind}"] += 1
            if kind == "DATA":
                self.finish(payload, "link_down")
            return
        self.counts[f"received_{kind}"] += 1
        if kind == "DATA":
            payload.cost += link.cost
        self.routers[destination].receive(source, kind, payload)

    def set_link(self, u, v, up):
        link = self.links[tuple(sorted((u, v)))]
        if link.up == up:
            return
        link.up, link.epoch = bool(up), link.epoch + 1
        self._oracle_cache = None
        row = {"time": self.time, "u": link.u, "v": link.v, "up": bool(up)}
        self.changes.append(row)
        self.record("link", u=link.u, v=link.v, up=bool(up))
        # Физическое событие известно наблюдателю, но не обработчикам Router.
        self.observe()

    def oracle(self):
        """Независимый эталон Флойда; используется только измеряющей частью."""
        if self._oracle_cache is None:
            n = self.node_count
            distance = [[0.0 if u == v else math.inf for v in range(n)] for u in range(n)]
            for link in self.links.values():
                if link.up:
                    distance[link.u][link.v] = distance[link.v][link.u] = link.cost
            for middle in range(n):
                for u in range(n):
                    for v in range(n):
                        distance[u][v] = min(distance[u][v],
                                             distance[u][middle] + distance[middle][v])
            self._oracle_cache = distance
        return self._oracle_cache

    def current_path(self, source, destination):
        path, cost = [source], 0.0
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

    def forwarding_costs(self):
        """Стоимость фактического пути по таблицам; общий хвост считаем один раз."""
        n = self.node_count
        result = [[math.inf] * n for _ in range(n)]
        for destination in range(n):
            known = {destination: 0.0}
            for source in range(n):
                node, chain, seen = source, [], set()
                while node not in known:
                    if node in seen:
                        known[node] = math.inf
                        break
                    seen.add(node)
                    route = self.routers[node].routes.get(destination)
                    link = (self.links.get(tuple(sorted((node, route.next_hop))))
                            if route is not None else None)
                    if link is None or not link.up:
                        known[node] = math.inf
                        break
                    chain.append((node, link.cost))
                    node = route.next_hop
                cost = known[node]
                for previous, step in reversed(chain):
                    cost += step
                    known[previous] = cost
            for source, cost in known.items():
                result[source][destination] = cost
        return result

    def observe(self):
        self._observation_dirty = False
        n, oracle = self.node_count, self.oracle()
        forwarding = self.forwarding_costs()
        available = routed = correct = 0
        for u in range(n):
            for v in range(n):
                if u == v:
                    continue
                route = self.routers[u].routes.get(v)
                expected = oracle[u][v]
                if math.isfinite(expected):
                    available += 1
                    good = math.isclose(forwarding[u][v], expected)
                    routed += good
                    correct += bool(good and route is not None
                                    and math.isclose(route.cost, expected))
                else:
                    correct += route is None
        total = n * (n - 1)
        row = {"time": self.time, "physical_fraction": available / total,
               "routed_fraction": routed / total, "correct_fraction": correct / total}
        if self.observations and self.observations[-1]["time"] == self.time:
            self.observations[-1] = row
        else:
            self.observations.append(row)

    @property
    def converged(self):
        if self._observation_dirty:
            self.observe()
        return self.observations[-1]["correct_fraction"] == 1.0

    def settle(self, duration=30.0):
        self.run(self.time + duration)
        if not self.converged:
            raise RuntimeError("Сеть не сошлась за отведённое модельное время")

    def generate_data(self, source, destination, ttl=None):
        if source not in self.routers or destination not in self.routers or source == destination:
            raise ValueError("Нужны два различных существующих узла")
        ttl = 2 * self.node_count if ttl is None else ttl
        if type(ttl) is not int or ttl < 1:
            raise ValueError("TTL должен быть положительным целым")
        packet = DataPacket(len(self.packets), source, destination, self.time, ttl)
        self.packets[packet.packet_id] = packet
        self.results[packet.packet_id] = {
            "packet_id": packet.packet_id, "source": source, "destination": destination,
            "created": self.time, "physically_reachable": math.isfinite(self.oracle()[source][destination]),
            "status": "pending", "finished": None, "delay": None, "path": "", "cost": None,
        }
        self.routers[source].receive(source, "DATA", packet)
        return packet.packet_id

    def finish(self, packet, status):
        result = self.results[packet.packet_id]
        if result["status"] != "pending":
            return
        result.update(status=status, finished=self.time, path="->".join(map(str, packet.path)),
                      delay=self.time - packet.created if status == "delivered" else None,
                      cost=packet.cost if status == "delivered" else None)

    def drain_data(self):
        self.run(self.time + 2 * self.node_count * max(link.delay for link in self.links.values()) + 0.01)
        if any(row["status"] == "pending" for row in self.results.values()):
            raise RuntimeError("После ограниченного дренирования остались незавершённые DATA")

    def routing_rows(self, phase=""):
        return [{"phase": phase, "router": u, "destination": v,
                 "next_hop": route.next_hop if route else None,
                 "cost": route.cost if route else None,
                 "status": "reachable" if route else "unreachable"}
                for u, router in self.routers.items() for v in self.routers if u != v
                for route in [router.routes.get(v)]]

    def convergence_windows(self, start, end):
        changes = [row for row in self.changes if start <= row["time"] < end]
        result = []
        for index, change in enumerate(changes):
            stop = changes[index + 1]["time"] if index + 1 < len(changes) else end
            candidate = None
            # Последний непрерывный корректный участок перед следующим изменением.
            previous = max((row for row in self.observations if row["time"] <= change["time"]),
                           key=lambda row: row["time"])
            if previous["correct_fraction"] == 1:
                candidate = change["time"]
            for row in self.observations:
                if change["time"] < row["time"] < stop:
                    if row["correct_fraction"] < 1:
                        candidate = None
                    elif candidate is None:
                        candidate = row["time"]
            result.append({**change, "window_end": stop,
                           "status": "converged" if candidate is not None else "censored",
                           "convergence": candidate - change["time"] if candidate is not None else None,
                           "censor_reason": "next_change" if index + 1 < len(changes) else "observation_end"})
        return result

    def average_observation(self, start, end, metric):
        if end <= start:
            raise ValueError("Пустой интервал измерения")
        rows = self.observations
        area = 0.0
        for index, row in enumerate(rows):
            left = max(start, row["time"])
            right = min(end, rows[index + 1]["time"] if index + 1 < len(rows) else end)
            if right > left:
                area += (right - left) * row[metric]
        return area / (end - start)
