"""Tests for tokflame.procs."""

from __future__ import annotations

import json
import unittest

from tokflame.procs import (
    _CIM_QUERY,
    McpUsageReport,
    ProcessInfo,
    ServerUsage,
    group_mcp_processes,
    is_host,
    parse_cim_json,
    parse_ps_output,
    server_label,
)


class TestParseCimJson(unittest.TestCase):
    def test_parse_cim_json_accepts_array_single_object_and_null_cmdline(self) -> None:
        array_payload = json.dumps(
            [
                {
                    "ProcessId": 100,
                    "ParentProcessId": 1,
                    "Name": "claude.exe",
                    "CommandLine": r"C:\bin\claude.exe",
                    "WorkingSetSize": 52_428_800,
                },
                {
                    "ProcessId": 101,
                    "ParentProcessId": 100,
                    "Name": "System",
                    "CommandLine": None,
                    "WorkingSetSize": None,
                },
            ]
        )
        items = parse_cim_json(array_payload)
        self.assertEqual(len(items), 2)
        self.assertEqual(
            items[0],
            ProcessInfo(
                pid=100,
                ppid=1,
                name="claude.exe",
                cmdline=r"C:\bin\claude.exe",
                rss_bytes=52_428_800,
            ),
        )
        self.assertEqual(items[1].pid, 101)
        self.assertEqual(items[1].cmdline, "")
        self.assertEqual(items[1].rss_bytes, 0)

        single_payload = json.dumps(
            {
                "ProcessId": 42,
                "ParentProcessId": 4,
                "Name": "node.exe",
                "CommandLine": None,
                "WorkingSetSize": 1024,
            }
        )
        single = parse_cim_json(single_payload)
        self.assertEqual(len(single), 1)
        self.assertEqual(single[0].pid, 42)
        self.assertEqual(single[0].cmdline, "")
        self.assertEqual(single[0].rss_bytes, 1024)

    def test_parse_cim_json_empty_and_invalid(self) -> None:
        self.assertEqual(parse_cim_json(""), [])
        self.assertEqual(parse_cim_json("   \n"), [])
        self.assertEqual(parse_cim_json("null"), [])
        with self.assertRaises(RuntimeError):
            parse_cim_json("{not valid json")
        with self.assertRaises(RuntimeError):
            parse_cim_json('"unexpected string"')

    def test_cim_query_forces_utf8_output_encoding(self) -> None:
        self.assertTrue(
            _CIM_QUERY.startswith(
                "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
            )
        )

    def test_parse_cim_json_handles_non_ascii_utf8_cmdlines(self) -> None:
        cmdline = r'node.exe "C:\Users\許功蓋\テスト\🔥app.js" --flag'
        payload = json.dumps(
            [
                {
                    "ProcessId": 321,
                    "ParentProcessId": 100,
                    "Name": "node.exe",
                    "CommandLine": cmdline,
                    "WorkingSetSize": 4096,
                }
            ],
            ensure_ascii=False,
        )
        procs = parse_cim_json(payload)
        self.assertEqual(len(procs), 1)
        self.assertEqual(procs[0].pid, 321)
        self.assertEqual(procs[0].cmdline, cmdline)


class TestParsePsOutput(unittest.TestCase):
    def test_parse_ps_output_reads_rss_kib_and_args_with_spaces(self) -> None:
        text = "  10     1  2048 node node /x/server.js --flag a b\n"
        procs = parse_ps_output(text)
        self.assertEqual(
            procs,
            [
                ProcessInfo(
                    pid=10,
                    ppid=1,
                    name="node",
                    cmdline="node /x/server.js --flag a b",
                    rss_bytes=2048 * 1024,
                )
            ],
        )

    def test_parse_ps_output_skips_blank_and_malformed_lines(self) -> None:
        text = (
            "\n"
            "  PID  PPID   RSS COMM ARGS\n"
            "   50     1  1024 claude claude --resume\n"
            "   51    50   512 helper\n"
            "short line\n"
        )
        procs = parse_ps_output(text)
        self.assertEqual(len(procs), 2)
        self.assertEqual(procs[0].pid, 50)
        self.assertEqual(procs[0].cmdline, "claude --resume")
        self.assertEqual(procs[1].pid, 51)
        self.assertEqual(procs[1].cmdline, "")


class TestHostDetection(unittest.TestCase):
    def test_is_host_matches_names_case_and_exe_suffix(self) -> None:
        for name in (
            "claude",
            "CLAUDE.EXE",
            "Codex.exe",
            "gemini",
            "OpenCode.EXE",
            "Cursor.exe",
            "copilot",
            "WINDSURF.exe",
        ):
            proc = ProcessInfo(pid=1, ppid=0, name=name, cmdline=name, rss_bytes=100)
            self.assertTrue(is_host(proc), f"Expected host for {name}")

    def test_is_host_detects_node_running_host_cli(self) -> None:
        cases = [
            ProcessInfo(
                pid=1,
                ppid=0,
                name="node.exe",
                cmdline=(
                    r'"C:\Program Files\nodejs\node.exe" '
                    r'C:\Users\u\AppData\Roaming\npm\node_modules\@openai\codex\bin\codex.js'
                ),
                rss_bytes=100,
            ),
            ProcessInfo(
                pid=2,
                ppid=0,
                name="node",
                cmdline="node /usr/local/bin/claude --resume",
                rss_bytes=100,
            ),
            ProcessInfo(
                pid=3,
                ppid=0,
                name="NODE.EXE",
                cmdline="node /opt/node_modules/@anthropic-ai/claude-code/cli.js",
                rss_bytes=100,
            ),
        ]
        for proc in cases:
            self.assertTrue(is_host(proc), f"Expected node host for {proc.cmdline}")

        non_host = ProcessInfo(
            pid=4,
            ppid=0,
            name="node",
            cmdline="node /x/claude-mcp/server.js --flag a b",
            rss_bytes=100,
        )
        self.assertFalse(is_host(non_host))


class TestServerLabel(unittest.TestCase):
    def test_server_label_variants(self) -> None:
        self.assertEqual(
            server_label("npx.cmd -y @jshookmcp/jshook@0.3.4", "npx.cmd"),
            "@jshookmcp/jshook@0.3.4",
        )
        self.assertEqual(
            server_label(r"cmd.exe /d /c C:\x\stealth-mcp.cmd", "cmd.exe"),
            "stealth-mcp",
        )
        self.assertEqual(
            server_label(r"uv.exe --directory E:\j run jadx_mcp_server.py", "uv.exe"),
            "jadx_mcp_server.py",
        )
        self.assertEqual(
            server_label("python -m mcp_server_git", "python"),
            "mcp_server_git",
        )
        self.assertEqual(
            server_label(r"C:\bin\frida-mcp.exe", "frida-mcp.exe"),
            "frida-mcp",
        )

    def test_server_label_additional_runners_and_fallbacks(self) -> None:
        self.assertEqual(
            server_label("uvx --with requests mcp-server-fetch", "uvx"),
            "mcp-server-fetch",
        )
        self.assertEqual(
            server_label("pnpm dlx @modelcontextprotocol/server-memory", "pnpm.cmd"),
            "@modelcontextprotocol/server-memory",
        )
        self.assertEqual(
            server_label("bunx @acme/mcp-tools", "bunx"),
            "@acme/mcp-tools",
        )
        self.assertEqual(
            server_label(r"python3.12.exe C:\scripts\my_mcp.py --stdio", "python3.12.exe"),
            "my_mcp.py",
        )
        self.assertEqual(
            server_label(r'cmd.exe /d /c "C:\Program Files\x\stealth-mcp.cmd"', "cmd.exe"),
            "stealth-mcp",
        )
        self.assertEqual(
            server_label("", "custom-mcp.exe"),
            "custom-mcp",
        )


class TestGroupMcpProcesses(unittest.TestCase):
    def test_group_counts_instances_sessions_and_excludes_shells(self) -> None:
        mib = 1024 * 1024
        procs = [
            ProcessInfo(pid=100, ppid=1, name="claude.exe", cmdline="claude.exe", rss_bytes=200),
            ProcessInfo(
                pid=110,
                ppid=100,
                name="cmd.exe",
                cmdline=r"cmd.exe /d /c C:\x\stealth-mcp.cmd",
                rss_bytes=10 * mib,
            ),
            ProcessInfo(
                pid=111,
                ppid=110,
                name="node.exe",
                cmdline=r"node.exe C:\x\stealth-mcp\index.js",
                rss_bytes=90 * mib,
            ),
            ProcessInfo(
                pid=120,
                ppid=100,
                name="pwsh.exe",
                cmdline="pwsh.exe -NoProfile -Command dir",
                rss_bytes=40 * mib,
            ),
            ProcessInfo(pid=200, ppid=1, name="CLAUDE.EXE", cmdline="CLAUDE.EXE", rss_bytes=200),
            ProcessInfo(
                pid=210,
                ppid=200,
                name="cmd.exe",
                cmdline=r"cmd.exe /d /c C:\x\stealth-mcp.cmd",
                rss_bytes=5 * mib,
            ),
            ProcessInfo(
                pid=211,
                ppid=210,
                name="node.exe",
                cmdline=r"node.exe C:\x\stealth-mcp\index.js",
                rss_bytes=45 * mib,
            ),
        ]

        report = group_mcp_processes(procs, platform="win32")
        self.assertIsInstance(report, McpUsageReport)
        self.assertEqual(report.platform, "win32")
        self.assertEqual(report.host_sessions, 2)
        self.assertEqual(len(report.servers), 1)
        expected_rss = (10 + 90 + 5 + 45) * mib
        self.assertEqual(
            report.servers[0],
            ServerUsage(
                label="stealth-mcp",
                instances=2,
                sessions=2,
                processes=4,
                total_rss_bytes=expected_rss,
            ),
        )
        self.assertEqual(report.servers[0].avg_rss_bytes, expected_rss // 2)
        self.assertEqual(report.total_instances, 2)
        self.assertEqual(report.total_processes, 4)
        self.assertEqual(report.total_rss_bytes, expected_rss)
        as_dict = report.to_dict()
        self.assertEqual(as_dict["host_sessions"], 2)
        self.assertEqual(as_dict["servers"][0]["avg_rss_bytes"], expected_rss // 2)

    def test_group_ignores_processes_not_under_a_host(self) -> None:
        procs = [
            ProcessInfo(
                pid=500,
                ppid=1,
                name="node",
                cmdline="node /opt/standalone-mcp/index.js",
                rss_bytes=50_000,
            ),
        ]
        report = group_mcp_processes(procs, platform="linux")
        self.assertEqual(report.servers, [])
        self.assertEqual(report.host_sessions, 0)
        self.assertEqual(report.total_instances, 0)
        self.assertEqual(report.total_processes, 0)
        self.assertEqual(report.total_rss_bytes, 0)

    def test_group_excludes_shell_markers_handles_nested_hosts_and_sorts(self) -> None:
        procs = [
            ProcessInfo(pid=10, ppid=1, name="claude", cmdline="claude", rss_bytes=100),
            # Excluded by cmdline markers even though executable is cmd.exe / env.
            ProcessInfo(
                pid=11,
                ppid=10,
                name="cmd.exe",
                cmdline="cmd.exe /c chcp 65001 >nul && echo hi",
                rss_bytes=999_999,
            ),
            ProcessInfo(
                pid=12,
                ppid=10,
                name="env",
                cmdline="env /tmp/claude/shell-snapshots/snap.sh",
                rss_bytes=999_999,
            ),
            # Two servers with equal RSS to verify alphabetical tie-break.
            ProcessInfo(
                pid=13,
                ppid=10,
                name="python",
                cmdline="python -m zeta_mcp",
                rss_bytes=1_000,
            ),
            ProcessInfo(
                pid=14,
                ppid=10,
                name="python",
                cmdline="python -m alpha_mcp",
                rss_bytes=1_000,
            ),
            # Nested subagent host with its own higher-RSS server.
            ProcessInfo(pid=20, ppid=10, name="codex", cmdline="codex", rss_bytes=100),
            ProcessInfo(
                pid=21,
                ppid=20,
                name="frida-mcp.exe",
                cmdline=r"C:\bin\frida-mcp.exe",
                rss_bytes=5_000,
            ),
        ]

        report = group_mcp_processes(procs, platform="linux")
        self.assertEqual(report.host_sessions, 2)
        self.assertEqual(
            [server.label for server in report.servers],
            ["frida-mcp", "alpha_mcp", "zeta_mcp"],
        )

    def test_group_distinguishes_instances_from_sessions(self) -> None:
        procs = [
            ProcessInfo(pid=10, ppid=1, name="claude.exe", cmdline="claude.exe", rss_bytes=100),
            ProcessInfo(
                pid=11, ppid=10, name="uvx.exe", cmdline="uvx.exe mcp-fetch", rss_bytes=300
            ),
            ProcessInfo(
                pid=12, ppid=10, name="uvx.exe", cmdline="uvx.exe mcp-fetch", rss_bytes=500
            ),
        ]
        report = group_mcp_processes(procs, platform="win32")
        self.assertEqual(report.host_sessions, 1)
        self.assertEqual(len(report.servers), 1)
        usage = report.servers[0]
        self.assertEqual(usage.instances, 2)
        self.assertEqual(usage.sessions, 1)
        self.assertEqual(usage.processes, 2)
        self.assertEqual(usage.total_rss_bytes, 800)
        self.assertEqual(usage.avg_rss_bytes, 400)
        self.assertEqual(
            ServerUsage(label="empty", instances=0, sessions=0, processes=0, total_rss_bytes=0)
            .avg_rss_bytes,
            0,
        )


class TestRealWorldWindowsLines(unittest.TestCase):
    """Command lines captured from a live Windows machine running many agent sessions."""

    def test_cmd_caret_escaped_npx_with_spaced_path(self) -> None:
        line = (
            r'C:\WINDOWS\system32\cmd.exe /d /s /c "C:\Program^ Files\nodejs\npx.cmd '
            r'^"-y^" ^"@jshookmcp/jshook@0.3.4^""'
        )
        self.assertEqual(server_label(line, "cmd.exe"), "@jshookmcp/jshook@0.3.4")

    def test_conhost_is_excluded_and_opencode_cli_is_a_host(self) -> None:
        procs = [
            ProcessInfo(1, 0, "claude.exe", "claude.exe", 100),
            ProcessInfo(2, 1, "conhost.exe", r"\??\C:\WINDOWS\system32\conhost.exe 0x4", 7),
            ProcessInfo(3, 1, "codebase-memory-mcp.exe", "codebase-memory-mcp.exe", 20),
            ProcessInfo(4, 0, "opencode-cli.exe", "opencode-cli.exe", 500),
            ProcessInfo(5, 4, "frida-mcp.exe", "frida-mcp.exe", 30),
        ]
        report = group_mcp_processes(procs, platform="win32")
        self.assertEqual(
            sorted(s.label for s in report.servers), ["codebase-memory-mcp", "frida-mcp"]
        )
        self.assertEqual(report.host_sessions, 2)


if __name__ == "__main__":
    unittest.main()
