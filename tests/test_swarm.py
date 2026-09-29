"""A swarm runs several agents at once, and loses none of them.

The agents of a swarm are independent by construction, so dispatching them one
after another was a long wait for no reason. What made running them together
unsafe was never the agents; it was the two things they would have shared. A
policy carries the trail it has walked and the money it has spent, and the store
index is one file that is read, appended to, and written back.

Both are tested here, because both would fail quietly: a shared trail would
produce a plausible trace for the wrong agent, and a lost index entry would
leave a run on disk that nothing can see.

No extras are needed — the simulated substrate is enough to have several agents
run at once.
"""

from __future__ import annotations

import pathlib
import tempfile
import unittest

from clickthrough.apps.defect_suite import get_app, scenarios
from clickthrough.orchestrator import Orchestrator, RunPlan, worker_count
from clickthrough.runner.simulated import SimulatedBrowser
from clickthrough.store import TraceStore
from clickthrough.vlm.scripted import PROFILES, ScriptedPolicy

SWARM = 8


class ASwarm(unittest.TestCase):
    def _run(self, *, workers: int, made: list | None = None, n_runs: int = SWARM):
        root = pathlib.Path(tempfile.mkdtemp())
        store = TraceStore(root / "runs")
        scenario = scenarios()["upgrade_workspace"]
        app = get_app(scenario.app_ref)

        def factory():
            policy = ScriptedPolicy(PROFILES["strong"])
            if made is not None:
                made.append(policy)
            return policy

        report = Orchestrator(store, lambda _app: SimulatedBrowser(app)).execute(
            RunPlan(
                scenario=scenario,
                app=app,
                policy_factory=factory,
                n_runs=n_runs,
                workers=workers,
            )
        )
        return store, report

    def test_every_agent_is_recorded_when_they_run_at_once(self) -> None:
        """A run that happened and cannot be seen is the failure to avoid.

        Two runs finishing together would each read the index before the other
        wrote it, and one of them would vanish from the list while its trace sat
        on disk.
        """
        store, report = self._run(workers=4)
        self.assertEqual(len(report.run_ids), SWARM)
        self.assertEqual(report.app_runs, SWARM)
        indexed = {entry["run_id"] for entry in store.history()}
        self.assertEqual(indexed, set(report.run_ids))
        for run_id in report.run_ids:
            self.assertTrue((store.root / run_id / "run.json").is_file())

    def test_each_agent_gets_its_own_policy(self) -> None:
        """One policy holds one trail. Shared, two agents write each other's."""
        made: list = []
        self._run(workers=4, made=made)
        self.assertGreaterEqual(len(made), SWARM)
        self.assertEqual(
            len({id(policy) for policy in made}),
            len(made),
            "a policy instance was handed to more than one agent",
        )

    def test_one_agent_is_still_sequential(self) -> None:
        """An ordinary run is unchanged, so nothing else has to be re-checked."""
        store, report = self._run(workers=1, n_runs=1)
        self.assertEqual(len(report.run_ids), 1)
        self.assertEqual(len(store.history()), 1)

    def test_the_swarm_is_bounded_and_honours_the_environment(self) -> None:
        import os

        from clickthrough.orchestrator import DEFAULT_WORKERS, ENV_WORKERS

        self.assertEqual(worker_count(1), 1, "one agent must not start four threads")
        self.assertEqual(worker_count(2), min(DEFAULT_WORKERS, 2))
        previous = os.environ.get(ENV_WORKERS)
        try:
            os.environ[ENV_WORKERS] = "2"
            self.assertEqual(worker_count(SWARM), 2)
            os.environ[ENV_WORKERS] = "not a number"
            self.assertEqual(worker_count(SWARM), DEFAULT_WORKERS)
        finally:
            if previous is None:
                os.environ.pop(ENV_WORKERS, None)
            else:
                os.environ[ENV_WORKERS] = previous


if __name__ == "__main__":
    unittest.main()
