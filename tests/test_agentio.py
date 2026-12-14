"""--json 结构化输出：给脚本和 AI Agent 读的那一层。"""

import io
import json
import subprocess
import sys
import unittest
from pathlib import Path

from shotx import agentio
from shotx.cli import parse
from shotx.export import CaptureOutcome

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"


class CaptureResultTest(unittest.TestCase):
    def test_成功结果带路径和尺寸(self):
        result = agentio.CaptureResult(
            mode="screen", path=Path("/tmp/a.png"), width=1920, height=1080,
        )
        data = result.payload()
        self.assertTrue(data["ok"])
        self.assertEqual(data["path"], "/tmp/a.png")
        self.assertEqual(data["width"], 1920)
        self.assertEqual(data["height"], 1080)
        self.assertEqual(data["width_px"], 1920)
        self.assertEqual(data["mode"], "screen")

    def test_失败结果只有错误信息(self):
        data = agentio.CaptureResult.failure("screen", "授权被取消").payload()
        self.assertFalse(data["ok"])
        self.assertEqual(data["error"], "授权被取消")
        self.assertNotIn("path", data)

    def test_输出是单行JSON(self):
        stream = io.StringIO()
        result = agentio.CaptureResult(
            mode="screen", path=Path("/tmp/中文 文件名.png"), width=800, height=600,
        )
        code = agentio.emit_result(result, stream=stream)
        self.assertEqual(code, agentio.EXIT_OK)
        text = stream.getvalue()
        self.assertEqual(text.count("\n"), 1, "必须是单行，方便 json.loads / jq")
        parsed = json.loads(text)
        # 中文不能被转义成 \uXXXX，否则人肉看日志也读不出来
        self.assertIn("中文 文件名.png", text)
        self.assertEqual(parsed["path"], "/tmp/中文 文件名.png")

    def test_失败退出码非零(self):
        stream = io.StringIO()
        code = agentio.emit_result(agentio.CaptureResult.failure("screen", "x"), stream=stream)
        self.assertEqual(code, agentio.EXIT_FAILED)
        self.assertNotEqual(code, 0)


class ModeGateTest(unittest.TestCase):
    def test_无人值守模式放行(self):
        for mode in ("screen", "window"):
            agentio.check_mode(mode)

    def test_选区模式被拒(self):
        with self.assertRaises(agentio.AgentError):
            agentio.check_mode("area")

    def test_拒绝信息里写了原因(self):
        with self.assertRaises(agentio.AgentError) as ctx:
            agentio.check_mode("area")
        self.assertIn("选区框", str(ctx.exception))


class FromOutcomeTest(unittest.TestCase):
    def test_写盘成功时带出路径(self):
        outcome = CaptureOutcome(path=Path("/tmp/x.png"), copied=True)
        result = agentio.CaptureResult.from_outcome("screen", outcome, (1920, 1080))
        self.assertTrue(result.ok)
        self.assertEqual(result.copied, True)
        self.assertEqual(result.width, 1920)

    def test_写盘失败原样传出去(self):
        outcome = CaptureOutcome(error="目录没有写入权限")
        result = agentio.CaptureResult.from_outcome("screen", outcome, None)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, "目录没有写入权限")

    def test_请求复制但没复制成功算失败(self):
        # 界面里这只是一行提示；命令行下调用方会以为剪贴板里已经有图了。
        outcome = CaptureOutcome(path=Path("/tmp/x.png"), copied=False,
                                 notes=["剪贴板不可用：gtk"])
        result = agentio.CaptureResult.from_outcome(
            "screen", outcome, (10, 10), copy_requested=True,
        )
        self.assertFalse(result.ok)
        self.assertIn("剪贴板不可用", result.error)

    def test_没有请求复制时不因为没复制而失败(self):
        outcome = CaptureOutcome(path=Path("/tmp/x.png"), copied=False)
        result = agentio.CaptureResult.from_outcome("screen", outcome, (10, 10))
        self.assertTrue(result.ok)


class CliParseTest(unittest.TestCase):
    def test_capture_json_能同时解析(self):
        args, _ = parse(["--capture", "screen", "--json"])
        self.assertEqual(args.capture, "screen")
        self.assertTrue(args.json)

    def test_json_默认关闭(self):
        args, _ = parse(["--capture", "screen"])
        self.assertFalse(args.json)


class LauncherGateTest(unittest.TestCase):
    """真的把进程跑起来，验证失败路径也吐出可解析的 JSON。"""

    def run_cli(self, *argv, env_extra=None):
        import os

        env = dict(os.environ)
        env["PYTHONPATH"] = str(APP)
        # 掐掉图形会话，走的是「没有 DISPLAY」那条短路，不会碰 GTK
        env.pop("WAYLAND_DISPLAY", None)
        env.pop("DISPLAY", None)
        env.pop("XAUTHORITY", None)
        env.update(env_extra or {})
        return subprocess.run(
            [sys.executable, "-m", "shotx", *argv],
            capture_output=True, text=True, env=env, timeout=60,
        )

    def test_选区模式直接拒绝且退出码非零(self):
        proc = self.run_cli("--capture", "area", "--json")
        self.assertNotEqual(proc.returncode, 0)
        data = json.loads(proc.stdout.strip())
        self.assertFalse(data["ok"])
        self.assertEqual(data["mode"], "area")

    def test_没有图形会话时也给JSON(self):
        proc = self.run_cli("--capture", "screen", "--json")
        self.assertNotEqual(proc.returncode, 0)
        data = json.loads(proc.stdout.strip())
        self.assertFalse(data["ok"])
        self.assertIn("图形会话", data["error"])

    def test_json配无关参数时报错(self):
        proc = self.run_cli("--settings", "--json")
        self.assertNotEqual(proc.returncode, 0)
        data = json.loads(proc.stdout.strip())
        self.assertFalse(data["ok"])
        self.assertIn("--capture", data["error"])

    def test_参数错误时不碰磁盘(self):
        # 拒绝一个用错的参数不该依赖 HOME 可写：之前这一步排在 Paths().ensure()
        # 后面，配置目录建不出来时会先失败，调用方看到的是另一种错误。
        proc = self.run_cli(
            "--capture", "area", "--json",
            env_extra={"HOME": "/nonexistent-shotx-no-perm"},
        )
        self.assertNotEqual(proc.returncode, 0)
        data = json.loads(proc.stdout.strip())
        self.assertFalse(data["ok"])
        self.assertIn("选区框", data["error"])


if __name__ == "__main__":
    unittest.main()
