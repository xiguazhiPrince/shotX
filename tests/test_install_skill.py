"""install.sh 的 skill 安装行为。

真的跑一遍安装脚本，但把 HOME 指到临时目录：既不污染当前用户，
也顺便验证「重跑一次是幂等的」。
"""

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALL = ROOT / "install.sh"
SKILL_SRC = ROOT / "skills" / "shotx" / "SKILL.md"


def _read_frontmatter(text: str) -> dict:
    """SKILL.md 开头的 --- ... --- 里必须是 name / description。"""
    if not text.startswith("---\n"):
        return {}
    end = text.index("\n---\n", 4)
    block = text[4:end]
    data = {}
    for line in block.splitlines():
        if ":" in line:
            key, _, value = line.partition(":")
            data[key.strip()] = value.strip()
    return data


class SkillFileTest(unittest.TestCase):
    def setUp(self):
        self.text = SKILL_SRC.read_text(encoding="utf-8")

    def test_存在且不空(self):
        self.assertTrue(SKILL_SRC.is_file())
        self.assertGreater(len(self.text), 500)

    def test_有合法的frontmatter(self):
        meta = _read_frontmatter(self.text)
        self.assertEqual(meta.get("name"), "shotx")
        self.assertTrue(meta.get("description"))

    def test_名字和安装目录一致(self):
        # install.sh 会把它装到 ~/.agents/skills/shotx/，目录名要和 name 对得上
        self.assertEqual(SKILL_SRC.parent.name, "shotx")

    def test_写清了json用法(self):
        self.assertIn("--capture screen --json", self.text)
        self.assertIn("--json", self.text)

    def test_写清了area不能自动跑(self):
        self.assertIn("area", self.text)
        # 必须真的警告，而不是只列出来
        self.assertIn("不要用", self.text)

    def test_写了重装路径(self):
        self.assertIn("github.com/xiguazhiPrince/shotX/releases", self.text)
        self.assertIn("apt install", self.text)
        self.assertIn("install.sh", self.text)

    def test_没有硬编码保存目录当唯一答案(self):
        # 路径可配置，文档不能让人/Agent 假设固定位置
        self.assertIn("以 `--json` 返回的 `path` 为准", self.text)


class InstallScriptTest(unittest.TestCase):
    def _install(self, home: Path, *args) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["HOME"] = str(home)
        env["SKIP_SELFTEST"] = "1"
        return subprocess.run(
            ["bash", str(INSTALL), *args],
            capture_output=True, text=True, env=env, timeout=180, cwd=ROOT,
        )

    def setUp(self):
        self.home = Path(self.mkdtemp())
        self.skill = self.home / ".agents" / "skills" / "shotx" / "SKILL.md"

    def mkdtemp(self) -> str:
        import tempfile

        path = tempfile.mkdtemp(prefix="shotx-install-")
        self.addCleanup(shutil.rmtree, path, True)
        return path

    def test_默认安装skill(self):
        proc = self._install(self.home)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(self.skill.is_file(), "默认应该写入 skill")

    def test_内容与源码一致(self):
        self._install(self.home)
        self.assertEqual(self.skill.read_bytes(), SKILL_SRC.read_bytes())

    def test_重跑是幂等的(self):
        self._install(self.home)
        proc = self._install(self.home)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        files = list((self.home / ".agents").rglob("*"))
        self.assertEqual([p for p in files if p.is_file()], [self.skill])

    def test_no_agent_skill_可关闭(self):
        proc = self._install(self.home, "--no-agent-skill")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(self.skill.exists())

    def test_不写skill_lock(self):
        # 那个台账归 skill 管理器管，安装脚本代写会让它的更新逻辑对不上账
        self._install(self.home)
        lock = self.home / ".agents" / ".skill-lock.json"
        self.assertFalse(lock.exists())

    def test_未知参数仍然被拒(self):
        proc = self._install(self.home, "--bogus")
        self.assertNotEqual(proc.returncode, 0)


if __name__ == "__main__":
    unittest.main()
