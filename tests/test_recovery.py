import copy
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import Mock, patch

from paperflow import episode_editor, import_jobs, recovery
from paperflow.model_study import ModelFailure
from paperflow.podcast_progress import Timeline, voice_label
from services.soulx import soulx


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.job = import_jobs.Job()
        self.cancelled = threading.Event()

    def test_child_script_log_survives_fast_completion_and_poll(self):
        from test_workspaces import SOURCE, reply

        job = self.job
        # Use a real child with a verified draft, without any model grant.
        request = {"paper": SOURCE, "draft": reply(), "script_only": True}
        original = job.cancelled.wait
        with patch.object(
            job.cancelled,
            "wait",
            side_effect=lambda seconds: False if seconds == 300 else original(seconds),
        ):
            job.run(request, duet=True)
        self.assertTrue(job.result and job.result["script_only"], job.error)
        with patch.dict(import_jobs.jobs, {"fixture": job}):
            data, status = import_jobs.poll("fixture")
        self.assertEqual(status, 200)
        events = data["timeline"]
        self.assertEqual(
            [e["kind"] for e in events], ["start", "step", "ready", "done"]
        )
        self.assertEqual({e["phase"] for e in events}, {"script"})
        self.assertNotIn(SOURCE["title"], str(events))
        self.assertNotIn("timeline", data["script"])

    def test_exhausted_budget_does_not_record_success(self):
        def stop(request, duet, folder):
            Timeline(folder).record("script", "正在核对台词和原文")
            (folder / "complete").touch()
            raise recovery.StopJob("已达到编稿请求上限")

        with (
            patch.object(self.job, "_process", side_effect=stop),
            patch.object(self.job.cancelled, "wait"),
        ):
            self.job.run({}, duet=True)
        self.assertEqual(self.job.events[-1]["kind"], "error")
        self.assertEqual(self.job.events[-1]["phase"], "script")

    def test_poll_keeps_fast_transitions_and_final_failure(self):
        log = Timeline(self.folder)
        log.record("source", "准备论文原文", "start")
        log.record("script", "核对台词")
        log.record("voice", "连接配音服务")
        for i in range(300):
            log(f"第 {i + 1} 句")
        log("第 300 句")
        self.job._refresh(self.folder)
        with patch.dict(import_jobs.jobs, {"fixture": self.job}):
            data, status = import_jobs.poll("fixture")
            self.assertEqual(status, 202)
            self.assertEqual(data["progress"], "第 300 句")
            self.assertLessEqual(len(data["timeline"]), 256)
            self.assertEqual(
                {e["phase"] for e in data["timeline"]}, {"source", "script", "voice"}
            )
            log.record("voice", "本次生成未完成", "error")
            self.job._refresh(self.folder)
            self.job.error = "服务暂时不可用"
            data, status = import_jobs.poll("fixture")
            self.assertEqual(status, 422)
            self.assertEqual(data["timeline"][-1]["kind"], "error")
            self.assertEqual(import_jobs.poll("fixture")[1], 404)

    def test_provider_status_cannot_persist_arbitrary_content(self):
        status = "正在合成 SoulX 双人对谈 · 7/60"
        self.assertEqual(voice_label(status), status)
        self.assertEqual(voice_label("自动续跑 · " + status), "自动续跑 · " + status)
        self.assertNotIn("secret", voice_label(status + " secret"))

    def test_restart_only_replays_exact_batches_and_invalidates_failed_tail(self):
        send = Mock(
            side_effect=[
                {"points": [1]},
                {"points": [2]},
                {"points": [3]},
                {"points": [4]},
            ]
        )
        batches = [
            {"duet": "extract", "material": {"text": text}}
            for text in ["first", "second"]
        ]
        run = recovery.Journal(self.folder, send, lambda _: None)
        run(batches[0], 5)
        run(batches[1], 5)
        run.reject_last()
        resume = recovery.Journal(self.folder, send, lambda _: None)
        self.assertEqual(resume(batches[0], 5), {"points": [1]})
        self.assertEqual(resume(batches[1], 5), {"points": [3]})
        self.assertIn("recovery", send.call_args.args[0])
        self.assertEqual(
            resume(dict(batches[0], instruction="changed"), 5), {"points": [4]}
        )
        self.assertEqual(send.call_count, 4)

    def test_scene_retry_replays_the_valid_fallback_without_a_second_charge(self):
        original = {"duet": "compose", "episode": True, "material": {"本段": "问题"}}
        retry = dict(original, material={"本段": "问题", "revision": "只用短句"})
        answer = {"turns": [["女", "需要什么条件？", 1], ["男", "需要对照。", 2]]}
        send = Mock(side_effect=[ModelFailure("format"), answer, answer])
        for _ in range(2):
            journal = recovery.Journal(self.folder, send, Mock())
            with self.assertRaises(ValueError):
                journal(original, 5)
            self.assertEqual(journal(retry, 5), answer)
        self.assertEqual(send.call_count, 2)
        journal.reject_last()
        self.assertEqual(
            recovery.Journal(self.folder, send, Mock())(original, 5), answer
        )
        self.assertEqual(send.call_count, 3)

    def test_restart_during_targeted_correction_skips_completed_review(self):
        # Force separate reviews using the byte limit, not a synthetic cursor.
        rows = [[0, "第一段" * 2300], [60, "第二段" * 2300]]
        turns = [
            {"text": "作者发现了问题。", "sources": [0]},
            {"text": "初稿遗漏了图片标号。", "sources": [1]},
        ]
        requests = []

        def send(batch, timeout):
            data = batch["material"]
            line = data["台词"][0]["id"]
            repair = "需要修改" in data
            requests.append((line, repair))
            if line == 0:
                return {"turns": []}
            if repair and len(requests) == 3:
                raise TimeoutError()
            text = "按她的说法，初稿漏标了。" if repair else "她说，初稿漏标了。"
            return {"turns": [{"id": 1, "text": text, "sources": [1]}]}

        def run():
            progress = Mock()
            journal = recovery.Journal(self.folder, send, progress)
            return episode_editor.audit(turns, rows, journal, "zh", progress)

        with self.assertRaises(recovery.RetryJob):
            run()
        reviewed = run()
        self.assertEqual(requests, [(0, False), (1, False), (1, True), (1, True)])
        self.assertEqual(reviewed[1]["text"], "按她的说法，初稿漏标了。")
        self.assertEqual((self.folder / "requests").stat().st_size, 4)

    def test_budget_and_grant_are_not_reset_by_restart(self):
        send = Mock(side_effect=ModelFailure("timeout"))
        with patch.object(recovery, "LIMIT", 2):
            for _ in range(2):
                with self.assertRaises(recovery.RetryJob):
                    recovery.Journal(self.folder, send, print)({}, 1)
            with self.assertRaisesRegex(recovery.StopJob, "上限"):
                recovery.Journal(self.folder, send, print)({}, 1)
        send.side_effect = ModelFailure("changed")
        with self.assertRaisesRegex(recovery.StopJob, "授权"):
            recovery.Journal(self.folder, send, print)({}, 1)
        self.assertEqual(send.call_count, 3)

    def test_workspace_scoped_by_content_model_and_options(self):
        request = {
            "paper": {"title": "文稿"},
            "speed": "normal",
            "dsh": {"path": "socket", "key": "private"},
        }
        with patch("paperflow.model_study.dsh_client") as make:
            make.return_value.return_value = {"route": "a" * 64}
            with recovery.workspace(request, self.folder, self.cancelled) as folder:
                (folder / "requests").write_bytes(b".")
                self.assertEqual(folder.stat().st_mode & 0o077, 0)
                self.assertNotIn("private", str(folder))
            other = copy.deepcopy(request)
            other["dsh"]["key"] = "new"
            self.assertEqual(recovery.identity(other), folder.name)
            self.assertNotEqual(
                recovery.identity(dict(other, speed="fast")), folder.name
            )
            self.assertNotEqual(
                recovery.identity(dict(other, paper={"title": "新"})), folder.name
            )
            make.return_value.return_value = {"route": "b" * 64}
            self.assertNotEqual(recovery.identity(other), folder.name)
            os.utime(folder, (0, 0))
            recovery.cleanup(self.folder)
            self.assertFalse(folder.exists())
            with recovery.workspace(request, self.folder, self.cancelled) as folder:
                self.cancelled.set()
            self.assertFalse(folder.exists())

    def test_script_checkpoint_skips_model_and_rejects_damage(self):
        prepare = Mock(return_value={"turns": [1]})
        for _ in range(2):
            self.assertEqual(
                recovery.resume_script({}, self.folder, prepare, print), {"turns": [1]}
            )
        self.assertEqual(prepare.call_count, 1)
        recovery.write(self.folder / "script.json", {"turns": [2]})
        self.assertEqual(
            recovery.resume_script({}, self.folder, prepare, print), {"turns": [1]}
        )
        self.assertEqual(prepare.call_count, 2)

    def test_worker_crash_resumes_in_same_job(self):
        # Real separate processes. The second one cannot call the first batch.
        spawn = subprocess.Popen
        script = """
from pathlib import Path
import os,sys,json
from paperflow.recovery import Journal,write
folder=Path(sys.argv[1])
json.load(sys.stdin)
def send(b,t):
    with (folder/'seen').open('a') as f:f.write(str(b['id']))
    return b
call=Journal(folder,send,print)
call({'id':1},1)
if not (folder/'crashed').exists():
    (folder/'crashed').touch()
    os._exit(7)
call({'id':2},1)
write(folder/'result',{'script':{'full':True},'mp3':'example'})
"""

        def start(args, **kwargs):
            return spawn([sys.executable, "-c", script, args[-1]], **kwargs)

        with patch("paperflow.import_jobs.subprocess.Popen", side_effect=start):
            result = self.job._process({}, True, self.folder)
        self.assertTrue(result["script"]["full"])
        self.assertEqual((self.folder / "seen").read_text(), "12")
        self.assertTrue((self.folder / "complete").exists())
        self.assertEqual(
            [row["kind"] for row in Timeline(self.folder).events],
            ["start", "retry", "resume"],
        )

    def test_cancel_backoff_and_terminal_failure_stop_immediately(self):
        def cancel(_):
            self.job.cancelled.set()
            return True

        with (
            patch.object(self.job, "_invoke", return_value=False) as invoke,
            patch.object(self.job.cancelled, "wait", side_effect=cancel),
        ):
            self.assertIsNone(self.job._process({}, True, self.folder))
            self.assertEqual(invoke.call_count, 1)
        self.job.cancelled.clear()

        def stop(*args):
            (self.folder / "error").write_text("授权过期")
            return True

        with (
            patch.object(self.job, "_invoke", side_effect=stop) as invoke,
            self.assertRaisesRegex(recovery.StopJob, "授权过期"),
        ):
            self.job._process({}, True, self.folder)
        self.assertEqual(invoke.call_count, 1)

    @unittest.skipUnless(find_spec("numpy"), "media runtime")
    def test_voice_restarts_from_first_unfinished_group(self):
        import numpy as np

        turns = [
            {"text": f"这段录音在讨论第{i}次测试的结果。", "speaker": "女男"[i % 2]}
            for i in range(10)
        ]
        script = {"title": "对谈", "turns": turns}
        calls = []

        def render(group, notify):
            calls.append(len(group))
            if len(calls) == 2:
                raise RuntimeError("lost worker")
            return [np.ones(800, dtype="f") * len(calls) for _ in group]

        with (
            patch("services.soulx.voice.shape", side_effect=lambda x: x),
            patch("services.soulx.voice.readback", return_value=(1, "")),
        ):

            def run():
                return list(
                    soulx.dialogue(
                        copy.deepcopy(script),
                        render,
                        object(),
                        lambda _: None,
                        self.folder,
                    )
                )

            with self.assertRaises(RuntimeError):
                run()
            resumed = run()
            self.assertEqual(calls, [8, 3, 3])
            self.assertEqual(float(resumed[0][0][0]), 1)
            self.assertEqual(float(resumed[8][0][0]), 3)
            next(self.folder.glob("speech-0-*.npz")).write_bytes(b"truncated")
            run()
            self.assertEqual(calls, [8, 3, 3, 8])
