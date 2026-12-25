"""One queue of jobs, and the agents that take them. No model decides who works next.

A job is `tier/scope` and touches the epochs it names. An agent takes any job whose epochs it never
touched, so nobody checks their own work. Lanes ask, the queue answers; the longest chain goes first.
Nothing here is a limit someone picked: job lengths, the overflow mark and the swarm size a run would
have needed are all read from the run itself."""
import math
import statistics
import threading
import time


def size(epochs, rule, host=None):
    """Agents at work at once: the coefficient times the epochs, and no more than the host can run."""
    wanted = max(1, math.ceil(rule['per_epoch'] * epochs))
    return min(wanted, host) if host else wanted


class Queue:
    def __init__(self, agents, rule, clock=time.time, first=0):
        self.agents = self.width = agents
        self.rule, self.clock, self.first = rule, clock, first      # agents named by an earlier start
        self.turn = threading.Condition(threading.RLock())
        self.jobs, self.seats, self.granted = {}, {}, {}
        self.stretch, self.seen, self.peak, self.began = {}, None, 0, None

    # what there is to do

    def add(self, job, nodes, needs=(), locks=()):
        """Known work: the epochs it touches, the jobs it waits for, the folders only one job may write."""
        with self.turn:
            self.jobs.setdefault(job, dict(
                tier=job.split('/')[0], nodes=frozenset(nodes), needs=tuple(needs), locks=frozenset(locks), state='known',
                ready=None, start=None, end=None, why=None, work=0.0, turns=0, landed=False, agents=[]))

    def lengths(self):
        """What a job of each tier takes: the middle one of those that ended, before that Legis's figure."""
        done = {}
        for j in self.jobs.values():
            if j['state'] == 'done' and j['turns']:
                done.setdefault(j['tier'], []).append(j['work'])
        return dict(self.rule['seconds'], **{tier: statistics.median(all_) for tier, all_ in done.items()})

    def chains(self):
        """For every open job, its own length and that of the longest chain waiting behind it."""
        behind, found, length = {}, {}, self.lengths()
        for name, job in self.jobs.items():
            for need in job['needs']:
                behind.setdefault(need, []).append(name)

        def chain(name):
            if name not in found:
                found[name] = 0
                found[name] = length[self.jobs[name]['tier']] + max(map(chain, behind.get(name, ())), default=0)
            return found[name]
        return {name: chain(name) for name, job in self.jobs.items() if job['state'] != 'done'}

    # asking and answering

    def ask(self, job):
        with self.turn:
            self._tick()
            self.jobs[job].update(state='asked', ready=self.clock())

    def wait(self, job):
        """Ask, and stand by until an agent is given: (its name, whether it is new)."""
        self.ask(job)
        with self.turn:
            while job not in self.granted:
                if self.take() is None:
                    self.turn.wait()
                else:
                    self.turn.notify_all()
            return self.granted.pop(job)

    def take(self):
        """Hand the most urgent job that can start to an agent: (job, agent), or None."""
        with self.turn:
            self._tick()
            running = [j for j in self.jobs.values() if j['state'] == 'running']
            held = {lock for j in running for lock in j['locks']}
            asked = [name for name, j in self.jobs.items() if j['state'] == 'asked']
            chain = self.chains() if asked else {}
            for name in sorted(asked, key=lambda n: -chain[n]):
                job = self.jobs[name]
                if job['locks'] & held:
                    job['why'] = 'folder'
                    continue
                if len(running) >= self.width:
                    job['why'] = 'agent' if self.width == self.agents else 'provider limit'
                    return None
                seat = self._seat(job)
                job.update(state='running', start=self.clock(), turns=job['turns'] + 1)
                job['agents'].append(seat)
                self.seats[seat].update(job=name, touched=self.seats[seat]['touched'] | job['nodes'])
                self.seats[seat]['jobs'].append(name)
                self.granted[name] = seat
                self.peak = max(self.peak, len(running) + 1)
                return name, seat
            return None

    def _seat(self, job):
        """The agent idle longest that never touched these epochs, else a new one. An agent that no
        open job allows any more, or one too many, leaves."""
        free = sorted((s for s, row in self.seats.items() if not row['job'] and not row['left']),
                      key=lambda s: self.seats[s]['since'])
        for seat in free:
            if not self.seats[seat]['touched'] & job['nodes']:
                return seat
        there = sum(not row['left'] for row in self.seats.values())
        for seat in free:
            useful = any(not self.seats[seat]['touched'] & j['nodes'] for j in self.jobs.values()
                         if j['state'] in ('known', 'asked'))
            if not useful or there >= self.agents + self.rule['spares']:
                self.seats[seat]['left'] = 'no job left for it' if not useful else 'made room'
                there -= 1
        name = f'agent-{self.first + len(self.seats) + 1:02}'
        self.seats[name] = dict(job=None, touched=frozenset(), jobs=[], since=self.clock(), left=None,
                                came=self.clock(), lost=[], work=0.0, nothing_ready=0.0, not_allowed=0.0)
        return name

    def give(self, job, seat, done=True):
        """The agent is free again. A job not done may be asked again; this agent never gets it back."""
        with self.turn:
            self._tick()
            row, now = self.jobs[job], self.clock()
            row.update(state='done' if done else 'known', end=now)
            self.seats[seat].update(job=None, since=now)
            self.turn.notify_all()

    def finish(self, job):
        """A job accepted without an agent: its results were already there."""
        with self.turn:
            if job in self.jobs and self.jobs[job]['state'] == 'known':
                self.jobs[job]['state'] = 'done'

    def lose(self, seat, why):
        with self.turn:
            self.seats[seat]['lost'].append(why)

    def narrow(self, width):
        with self.turn:
            self.width = max(1, min(width, self.agents))
            self.turn.notify_all()

    def overflows(self, job, written, landed=False):
        """Whether an agent has written, thinking included, more since its last finished piece than any
        agent of its tier did before one of its own. `landed`: it has just finished one, so its stretch
        counts from now on. Answered only once more agents of the tier have finished a piece than are at
        work without one: until then nobody knows what a normal stretch is."""
        tier = job.split('/')[0]
        with self.turn:
            if landed:
                self.jobs[job]['landed'] = True
                self.stretch[tier] = max(written, self.stretch.get(tier, 0))
                return False
            mine = [j for j in self.jobs.values() if j['tier'] == tier]
            return (sum(j['landed'] for j in mine) > sum(j['state'] == 'running' and not j['landed'] for j in mine)
                    and written > self.stretch.get(tier, math.inf))

    # the record

    def _tick(self):
        """Count the time since the last change to whoever worked or stood idle in it."""
        now = self.clock()
        self.began = now if self.began is None else self.began
        passed, self.seen = now - (now if self.seen is None else self.seen), now
        waiting = any(j['state'] == 'asked' for j in self.jobs.values())
        for row in self.seats.values():
            if row['job']:
                row['work'] += passed
                self.jobs[row['job']]['work'] += passed
            elif not row['left']:
                row['not_allowed' if waiting else 'nothing_ready'] += passed

    def record(self, epochs=None):
        with self.turn:
            self._tick()
            work = sum(r['work'] for r in self.seats.values())
            idle = sum(r['nothing_ready'] + r['not_allowed'] for r in self.seats.values())
            handed = {n: j for n, j in self.jobs.items() if j['turns']}
            return dict(
                agents=self.agents, started=len(self.seats), most_at_once=self.peak,
                dispatches=sum(j['turns'] for j in handed.values()),
                idle_share=round(idle / (work + idle), 3) if work + idle else 0,
                by_agent={s: dict(jobs=r['jobs'], work=round(r['work'], 3), lost=r['lost'], left=r['left'],
                                  idle_nothing_ready=round(r['nothing_ready'], 3),
                                  idle_not_allowed=round(r['not_allowed'], 3)) for s, r in self.seats.items()},
                by_job={n: dict(ready=j['ready'], start=j['start'], end=j['end'], waited_for=j['why'],
                                agents=j['agents']) for n, j in handed.items()},
                longest_stretch=dict(self.stretch),
                needed_per_epoch=self.needed(epochs) if epochs else None)

    def needed(self, epochs):
        """The smallest swarm that would have been as fast as the fastest, for each epoch. Healing waits
        for test reports, not for agents, so it is left out."""
        jobs = {n: j for n, j in self.jobs.items() if j['state'] == 'done' and j['turns'] and j['tier'] != 'healing'}
        if not jobs:
            return None
        spans = {}
        for width in range(1, epochs + 2):
            spans[width] = self.replay(jobs, width)
        best = min(spans.values())
        return round(next(w for w, span in spans.items() if math.isclose(span, best)) / epochs, 2)

    def replay(self, jobs, width):
        """How long these jobs take with so many agents, by this same queue on a pretend clock."""
        now = [0.0]
        queue = Queue(width, self.rule, lambda: now[0])
        lag, due, running = {}, {}, {}
        for name, job in jobs.items():
            needs = [n for n in job['needs'] if n in jobs]
            before = max((jobs[n]['end'] for n in needs), default=self.began)
            lag[name] = max(0.0, job['ready'] - before)
            queue.add(name, job['nodes'], needs, job['locks'])
            if not needs:
                due[name] = lag[name]
        while due or running or any(j['state'] == 'asked' for j in queue.jobs.values()):
            for name in [n for n, at in due.items() if at <= now[0]]:
                del due[name]
                queue.ask(name)
            while (taken := queue.take()):
                running[taken] = now[0] + jobs[taken[0]]['work']
            if not running and not due:
                break
            now[0] = min([*running.values(), *due.values()])
            for (name, seat) in [k for k, at in running.items() if at <= now[0]]:
                del running[name, seat]
                queue.give(name, seat)
                done = {n for n, j in queue.jobs.items() if j['state'] == 'done'}
                for later, job in queue.jobs.items():
                    if job['state'] == 'known' and later not in due and job['needs'] and set(job['needs']) <= done:
                        due[later] = now[0] + lag[later]
        return now[0]
