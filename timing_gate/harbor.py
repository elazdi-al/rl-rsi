"""Harbor 0.27 verifier. Select this class as the final verifier for the VF2 trial."""
import asyncio
import base64
import os
import shlex
import tempfile
from pathlib import Path

from harbor.models.verifier.result import VerifierResult
from harbor.verifier.verifier import Verifier

from . import ledger, package


class CertifiedTiming(Verifier):
    def __init__(self, *, ledger_dir, grade, **kwargs):
        super().__init__(**kwargs)
        self.ledger = Path(ledger_dir).resolve()
        self.grade = grade

    def publish(self, payout):
        paths = self.trial_paths
        paths.verifier_dir.mkdir(parents=True, exist_ok=True)
        paths.reward_json_path.unlink(missing_ok=True)
        with tempfile.NamedTemporaryFile(dir=paths.verifier_dir, delete=False) as out:
            out.write(f"{payout}\n".encode("ascii"))
        os.replace(out.name, paths.reward_text_path)
        return VerifierResult(rewards={"reward": payout})

    @staticmethod
    async def observed(func, *args):
        # Cancellation must not release the lease while a monitor thread is still running.
        task = asyncio.create_task(asyncio.to_thread(func, *args))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise

    async def evaluate(self, consumer):
        script = shlex.quote(Path(package.__file__).read_text())
        module = shlex.quote(ledger.module_for_grade(self.ledger, self.grade))
        result = await self.environment.exec(f"python3 -I -c {script} {module}", timeout_sec=30)
        raw = (result.stdout or "").strip()
        if result.return_code or len(raw) > 4 * ((package.LIMIT + 2) // 3):
            raise ValueError("missing or oversized submission")
        snapshot = base64.b64decode(raw, validate=True)
        timing, complete = await self.observed(ledger.measure, self.ledger, self.grade, consumer, snapshot)
        if complete:
            return timing
        ordinary = timing == 1 and (await super().verify()).rewards == {"reward": 1}
        return await self.observed(ledger.finish, self.ledger, self.grade, consumer, ordinary)

    async def verify(self):
        self.publish(0)
        consumer = str(self.trial_paths.trial_dir.resolve())
        try:
            if self.step_name is not None or self.task.config.verifier.environment_mode != "separate":
                raise ValueError("the certified gate requires a separate, single-step verifier")
            with ledger.ownership(self.ledger, self.grade):
                ledger.close_interrupted(self.ledger, self.grade, consumer)
                ledger.reserve(self.ledger, self.grade, consumer)
                try:
                    return self.publish(await self.evaluate(consumer))
                finally:
                    ledger.close_interrupted(self.ledger, self.grade, consumer)
        except asyncio.CancelledError:
            self.publish(0)
            raise
        except Exception:
            self.logger.exception("Certified timing grade failed closed")
            return self.publish(0)


CertifiedVF2 = CertifiedTiming  # existing Harbor task configurations
