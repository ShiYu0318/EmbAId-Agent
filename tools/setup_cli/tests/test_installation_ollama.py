from __future__ import annotations

import http.server
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from setup_cli.core.commands import CommandResult
from setup_cli.core.models import CheckResult, DoctorReport, Status
from setup_cli.installation.command import InstallCommandResult
from setup_cli.installation.configuration import ConfigurationManager
from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.executor import (
    ExecutionAuthorization,
    execute_installation,
    planning_fingerprint,
)
from setup_cli.installation.macos import MacOSInstallerAdapter, _parse_lsof_listener
from setup_cli.installation.models import (
    ActionCondition,
    ActionResult,
    ActionStatus,
    ActionType,
    CancellationToken,
    ConditionEvidence,
    ConditionOutcome,
    ConfirmationType,
    DependencyPolicy,
    InstallAction,
    InstallationPlan,
    InstallationResult,
    InstallationStatus,
    OwnedResource,
    ProgressEvent,
    SetupMode,
)
from setup_cli.installation.ollama import (
    OllamaHTTPClient,
    OllamaResponse,
    OwnedOllamaProcess,
    model_is_present,
)
from setup_cli.installation.planner import (
    CHECK_IDS,
    ConfigurationFacts,
    ConfigurationState,
    PlannerOptions,
    plan_installation,
)
from setup_cli.providers.ollama import check_installation_in_context

ENDPOINT = "http://localhost:11434"


class _FakeSocket:
    def settimeout(self, _timeout):
        pass

    def shutdown(self, _how):
        pass

    def close(self):
        pass


class _FakeHTTPConnection:
    def __init__(self, response):
        self.response = response
        self.sock = None

    def connect(self):
        self.sock = _FakeSocket()

    def request(self, *_args, **_kwargs):
        pass

    def getresponse(self):
        self.response.status = 200
        return self.response

    def close(self):
        self.response.close()


def _fake_pull_transport(response):
    return patch(
        "setup_cli.installation.ollama.http.client.HTTPConnection",
        return_value=_FakeHTTPConnection(response),
    )


class _ChunkedPullServer:
    def __init__(self, chunks=(), tags_payload=None, content_length=None):
        self.chunks = chunks
        self.tags_payload = tags_payload
        self.content_length = content_length
        self.started = threading.Event()
        self.release = threading.Event()
        self.server = None
        self.thread = None
        self._create_server()

    def _create_server(self):
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                pass

            def do_GET(self):
                payload = json.dumps(owner.tags_payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_POST(self):
                size = int(self.headers.get("Content-Length", "0"))
                self.rfile.read(size)
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                if owner.content_length is None:
                    self.send_header("Transfer-Encoding", "chunked")
                else:
                    self.send_header("Content-Length", str(owner.content_length))
                self.end_headers()
                try:
                    if owner.content_length is not None:
                        self.wfile.write(b"".join(owner.chunks))
                        self.wfile.flush()
                        self.close_connection = True
                        self.connection.shutdown(1)
                        return
                    for item in owner.chunks:
                        if isinstance(item, (int, float)):
                            owner.started.set()
                            if not owner.release.wait(float(item)):
                                continue
                        else:
                            payload = item
                            self.wfile.write(f"{len(payload):X}\r\n".encode())
                            self.wfile.write(payload + b"\r\n")
                            self.wfile.flush()
                            owner.started.set()
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass

        class IsolatedTestHTTPServer(http.server.ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                import sys

                # Client cancellation deliberately resets its own localhost
                # request; keep that expected disconnect quiet and surface all
                # other test-server exceptions normally.
                if isinstance(sys.exc_info()[1], ConnectionResetError):
                    return
                super().handle_error(request, client_address)

        self.server = IsolatedTestHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = False
        self.server.block_on_close = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def endpoint(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


class FakeOllama:
    def __init__(self, responses=(), *, dimension=768, pull_result="success"):
        self.responses = list(responses)
        self.dimension = dimension
        self.pull_result = pull_result
        self.pull_calls = []

    def tags(self, _endpoint):
        if self.responses:
            return self.responses.pop(0)
        return OllamaResponse("present", ("llama3:latest", "nomic-embed-text:latest"))

    def pull(self, endpoint, model, cancellation, action_id, on_progress):
        self.pull_calls.append((endpoint, model))
        if on_progress:
            on_progress(
                ProgressEvent(
                    action_id,
                    ActionStatus.RUNNING,
                    "ollama.download.progress",
                    elapsed_seconds=1.0,
                )
            )
        return "cancelled" if cancellation.is_cancelled else self.pull_result

    def embedding_dimension(self, _endpoint, _model, _cancellation=None):
        return self.dimension


class FakeProcess:
    pid = 445566

    def __init__(self):
        self.returncode = None
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def kill(self):
        self.killed = True
        self.returncode = -9

    def wait(self, timeout=None):
        if self.returncode is None:
            raise subprocess.TimeoutExpired("ollama", timeout)
        return self.returncode


class OllamaPreparationTests(unittest.TestCase):
    def test_ollama_version_probe_timeout_is_overridable_without_changing_default(
        self,
    ) -> None:
        executable = Path("/selected/ollama")
        environment = {"PATH": "/selected"}
        for timeout in (3.0, 15.0):
            with self.subTest(timeout=timeout):
                with patch(
                    "setup_cli.providers.ollama.run_command",
                    return_value=CommandResult(
                        str(executable), 0, "ollama version is 0.5.0\n"
                    ),
                ) as run:
                    kwargs = {} if timeout == 3.0 else {"timeout": timeout}
                    result = check_installation_in_context(
                        True, environment, executable, **kwargs
                    )
                self.assertEqual(result.status, Status.PASS)
                self.assertEqual(run.call_args.kwargs["timeout"], timeout)

    def setUp(self):
        # Integration plans target the supported adapter host while exercising
        # fake processes and HTTP. Unsupported-host rejection remains covered
        # by the executor's dedicated gate tests.
        patcher = patch(
            "setup_cli.installation.executor.platform",
            SimpleNamespace(system=lambda: "Darwin", machine=lambda: "arm64"),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        adapter_patcher = patch(
            "setup_cli.installation.macos.platform",
            SimpleNamespace(system=lambda: "Darwin", machine=lambda: "arm64"),
        )
        adapter_patcher.start()
        self.addCleanup(adapter_patcher.stop)
        probe_patcher = patch(
            "setup_cli.deployments.local.run_command",
            side_effect=self._run_script_probe_fixture,
        )
        probe_patcher.start()
        self.addCleanup(probe_patcher.stop)

    @staticmethod
    def _run_script_probe_fixture(command, **kwargs):
        """Resolve shell-shaped test tools without requiring POSIX execution."""
        executable = Path(command[0])
        if not executable.is_absolute():
            environment = kwargs.get("env") or os.environ
            path_value = next(
                (value for key, value in environment.items() if key.lower() == "path"),
                None,
            )
            selected = shutil.which(command[0], path=path_value)
            if selected is None:
                return CommandResult(str(command[0]), None, error="not_found")
            executable = Path(selected)
        try:
            source = executable.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return CommandResult(str(command[0]), None, error="not_found")
        exit_match = re.search(r"(?m)^\s*exit\s+(\d+)\s*$", source)
        if exit_match:
            return CommandResult(str(command[0]), int(exit_match.group(1)))
        output_parts = []
        for match in re.finditer(r"(?:printf|echo)\s+(['\"])(.*?)\1", source):
            output_parts.append(match.group(2).replace("\\n", "\n"))
            if match.group(0).lstrip().startswith("echo"):
                output_parts.append("\n")
        if not output_parts:
            return CommandResult(str(command[0]), 1)
        return CommandResult(str(command[0]), 0, "".join(output_parts))

    def _final_verification_root(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        (root / "apps" / "api").mkdir(parents=True)
        repository = Path(__file__).resolve().parents[3]
        for relative in ("package.json", ".nvmrc", "apps/api/pyproject.toml"):
            destination = root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(repository / relative, destination)
        artifact = root / "apps" / "widget" / "dist" / "widget.js"
        artifact.parent.mkdir(parents=True)
        artifact.write_bytes(b"synthetic widget bundle")
        (root / "apps" / "api" / ".env").write_text(
            "DEFAULT_CHAT_PROVIDER=ollama\n"
            "DEFAULT_CHAT_MODEL=llama3\n"
            "DEFAULT_EMBEDDING_PROVIDER=ollama\n"
            "DEFAULT_EMBEDDING_MODEL=nomic-embed-text\n"
            "EMBEDDING_DIMENSIONS=768\n"
            f"OLLAMA_BASE_URL={ENDPOINT}\n",
            encoding="utf-8",
        )
        environment = {"JWT_SECRET": "synthetic-jwt-secret-" + "x" * 32}
        context = ExecutionContext(root)
        return root, context, ConfigurationManager(context, environ=environment)

    def execute(self, adapter, action, context, **kwargs):
        # These tests exercise the macOS adapter contract with controlled
        # processes and transports; host support is tested separately.
        with (
            patch(
                "setup_cli.installation.macos.platform",
                SimpleNamespace(system=lambda: "Darwin", machine=lambda: "arm64"),
            ),
        ):
            return adapter.execute(
                action,
                context,
                cancellation=kwargs.get("cancellation", CancellationToken()),
                prior_results=kwargs.get("prior_results", ()),
                owned_resources=kwargs.get("owned_resources", ()),
                register_owned_resource=kwargs.get("register", lambda _resource: None),
                on_progress=kwargs.get("on_progress"),
            )

    def test_ollama_reuse_verifies_same_executable_and_hands_off_context(self):
        with tempfile.TemporaryDirectory() as temporary:
            executable = Path(temporary) / "ollama"
            executable.write_text("synthetic", encoding="utf-8")
            executable.chmod(0o700)
            action = InstallAction(
                "ollama.reuse",
                ActionType.REUSE,
                ("ollama.installed",),
                description_key="test.ollama.reuse",
            )
            context = ExecutionContext(Path(temporary))
            with (
                patch(
                    "setup_cli.installation.macos._selected_tool",
                    return_value=executable,
                ),
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    return_value=CheckResult(
                        "ollama.installed",
                        "provider",
                        Status.PASS,
                        "ok",
                        detected_version="0.1.0",
                    ),
                ) as inspect,
            ):
                result = self.execute(MacOSInstallerAdapter(), action, context)
            self.assertEqual(result.status, ActionStatus.SUCCESS, result.error_code)
            self.assertEqual(result.satisfied_check_ids, ("ollama.installed",))
            self.assertEqual(result.context_update.executable, executable)
            inspect.assert_called_once_with(
                "ollama.installed", "ollama", executable, context
            )

    def test_ollama_reuse_runs_selected_executable_probe_portably(self):
        with tempfile.TemporaryDirectory() as temporary:
            executable = self._write_tool(
                Path(temporary) / ("ollama.exe" if os.name == "nt" else "ollama"),
                'echo "ollama version 0.5.0"',
            )
            action = InstallAction(
                "ollama.reuse",
                ActionType.REUSE,
                ("ollama.installed",),
                description_key="test.ollama.reuse",
            )
            context = ExecutionContext(Path(temporary), ollama_path=executable)

            with patch(
                "setup_cli.providers.ollama.run_command",
                side_effect=self._run_script_probe_fixture,
            ) as version_probe:
                result = self.execute(MacOSInstallerAdapter(), action, context)

            self.assertEqual(
                result.status,
                ActionStatus.SUCCESS,
                (
                    result.error_code,
                    executable.is_file(),
                    os.access(executable, os.X_OK),
                    [
                        (Path(call.args[0][0]).name, tuple(call.args[0][1:]))
                        for call in version_probe.call_args_list
                    ],
                ),
            )
            version_probe.assert_called_once()
            self.assertEqual(
                version_probe.call_args.args[0], [str(executable), "--version"]
            )
            self.assertEqual(result.context_update.executable, executable)
            self.assertEqual(result.satisfied_check_ids, ("ollama.installed",))

    @staticmethod
    def _write_tool(path: Path, body: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o700)
        return path

    @unittest.skipUnless(
        os.name == "posix",
        "Synthetic Homebrew install requires POSIX absolute paths and Cellar layout",
    )
    def test_ollama_install_decision_uses_real_version_probe_states(self):
        action = InstallAction(
            "ollama.install",
            ActionType.INSTALL,
            ("ollama.installed",),
            confirmation_type=ConfirmationType.INDIVIDUAL,
            description_key="test.ollama.install",
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bin_dir = root / "bin"
            brew_name = "brew.exe" if os.name == "nt" else "brew"
            brew = self._write_tool(bin_dir / brew_name, 'echo "Homebrew 4.4.0"')
            prefix = root / "opt" / "ollama"

            class Runner:
                def __init__(self):
                    self.calls = []

                def run(self, executable, args, context, **_kwargs):
                    self.calls.append((executable, args))
                    if args == ("install", "ollama"):
                        OllamaPreparationTests._write_tool(
                            prefix / "bin" / "ollama", 'echo "ollama version 0.5.0"'
                        )
                        return InstallCommandResult(0)
                    if args == ("--prefix", "ollama"):
                        return InstallCommandResult(0, stdout=str(prefix))
                    return InstallCommandResult(1)

            runner = Runner()
            context = ExecutionContext(root, path_entries=(bin_dir,))
            with (
                patch(
                    "setup_cli.installation.macos._formula_prefix_valid",
                    return_value=True,
                ),
                patch(
                    "setup_cli.installation.macos._find_executable", return_value=None
                ),
            ):
                result = self.execute(
                    MacOSInstallerAdapter(runner=runner), action, context
                )
            self.assertEqual(result.status, ActionStatus.SUCCESS, result.error_code)
            self.assertEqual(result.context_update.tool, "ollama")
            self.assertEqual(
                result.context_update.executable, prefix / "bin" / "ollama"
            )
            self.assertIn((brew, ("install", "ollama")), runner.calls)

        for body, explicit, expected_status in (
            ('echo "Ollama build unknown"', False, ActionStatus.FAILED),
            ("exit 7", False, ActionStatus.FAILED),
            ('echo "ollama version 0.5.0"', True, ActionStatus.SUCCESS),
        ):
            with (
                self.subTest(body=body, explicit=explicit),
                tempfile.TemporaryDirectory() as temporary,
            ):
                root = Path(temporary)
                selected = self._write_tool(root / "ollama", body)
                runner = unittest.mock.Mock()
                current = ExecutionContext(
                    root,
                    ollama_path=selected if explicit else None,
                    path_entries=(root,) if not explicit else (),
                )
                result = self.execute(
                    MacOSInstallerAdapter(runner=runner), action, current
                )
                self.assertEqual(result.status, expected_status)
                runner.run.assert_not_called()

    def test_ollama_install_rejects_explicit_missing_path_without_homebrew_fallback(
        self,
    ):
        action = InstallAction(
            "ollama.install",
            ActionType.INSTALL,
            ("ollama.installed",),
            confirmation_type=ConfirmationType.INDIVIDUAL,
            description_key="test.ollama.install",
        )
        runner = unittest.mock.Mock()
        with tempfile.TemporaryDirectory() as temporary:
            context = ExecutionContext(
                Path(temporary), ollama_path=Path("/missing/ollama")
            )
            result = self.execute(MacOSInstallerAdapter(runner=runner), action, context)
        self.assertEqual(result.status, ActionStatus.FAILED)
        runner.run.assert_not_called()

    def test_registration_interrupt_before_transfer_cleans_process_once(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            executable = self._write_tool(
                root / "ollama", 'echo "ollama version 0.5.0"'
            )
            process = FakeProcess()
            adapter = MacOSInstallerAdapter(
                ollama_client=FakeOllama((OllamaResponse("unavailable"),)),
                process_factory=unittest.mock.Mock(return_value=process),
            )
            action = InstallAction(
                "ollama.service.start_temp",
                ActionType.START_TEMPORARY_SERVICE,
                ("ollama.service",),
                confirmation_type=ConfirmationType.INDIVIDUAL,
                description_key="test.service.start",
                service_endpoint=ENDPOINT,
            )
            with (
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    return_value=CheckResult(
                        "ollama.installed", "provider", Status.PASS, "ok"
                    ),
                ),
                patch(
                    "setup_cli.installation.command._terminate_process_group",
                    return_value=True,
                ) as cleanup,
            ):
                result = self.execute(
                    adapter,
                    action,
                    ExecutionContext(root, ollama_path=executable),
                    register=lambda _handle: (_ for _ in ()).throw(KeyboardInterrupt()),
                )
            self.assertEqual(result.status, ActionStatus.CANCELLED)
            self.assertEqual(result.error_code, "installer.cancelled")
            cleanup.assert_called_once_with(process, process.pid)

    def test_registration_failure_before_transfer_cleans_process_once(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            executable = self._write_tool(
                root / "ollama", 'echo "ollama version 0.5.0"'
            )
            process = FakeProcess()
            adapter = MacOSInstallerAdapter(
                ollama_client=FakeOllama((OllamaResponse("unavailable"),)),
                process_factory=unittest.mock.Mock(return_value=process),
            )
            action = InstallAction(
                "ollama.service.start_temp",
                ActionType.START_TEMPORARY_SERVICE,
                ("ollama.service",),
                confirmation_type=ConfirmationType.INDIVIDUAL,
                description_key="test.service.start",
                service_endpoint=ENDPOINT,
            )
            with (
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    return_value=CheckResult(
                        "ollama.installed", "provider", Status.PASS, "ok"
                    ),
                ),
                patch(
                    "setup_cli.installation.command._terminate_process_group",
                    return_value=True,
                ) as cleanup,
            ):
                result = self.execute(
                    adapter,
                    action,
                    ExecutionContext(root, ollama_path=executable),
                    register=lambda _handle: (_ for _ in ()).throw(RuntimeError()),
                )
            self.assertEqual(result.status, ActionStatus.FAILED)
            self.assertEqual(result.error_code, "installer.process_start_failed")
            cleanup.assert_called_once_with(process, process.pid)

    def test_unparseable_ollama_version_is_not_treated_as_missing(self):
        action = InstallAction(
            "ollama.install",
            ActionType.INSTALL,
            ("ollama.installed",),
            confirmation_type=ConfirmationType.INDIVIDUAL,
            description_key="test.ollama.install",
        )
        with tempfile.TemporaryDirectory() as temporary:
            executable = self._write_tool(
                Path(temporary) / "ollama", 'echo "Ollama development build"'
            )
            runner = unittest.mock.Mock()
            result = self.execute(
                MacOSInstallerAdapter(runner=runner),
                action,
                ExecutionContext(Path(temporary), ollama_path=executable),
            )
        self.assertEqual(result.status, ActionStatus.FAILED)
        runner.run.assert_not_called()

    def test_ollama_probe_timeout_is_not_treated_as_missing(self):
        action = InstallAction(
            "ollama.install",
            ActionType.INSTALL,
            ("ollama.installed",),
            confirmation_type=ConfirmationType.INDIVIDUAL,
            description_key="test.ollama.install",
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            executable = self._write_tool(
                root / ("ollama.exe" if os.name == "nt" else "ollama"), "exit 0"
            )
            runner = unittest.mock.Mock()
            with (
                patch(
                    "setup_cli.providers.ollama.run_command",
                    return_value=CommandResult(str(executable), None, timed_out=True),
                ) as probe,
                patch("setup_cli.installation.macos._find_brew", return_value=None) as brew,
            ):
                result = self.execute(
                    MacOSInstallerAdapter(runner=runner),
                    action,
                    ExecutionContext(root, ollama_path=executable),
                )
        probe.assert_called_once()
        brew.assert_not_called()
        self.assertEqual(result.status, ActionStatus.FAILED)
        runner.run.assert_not_called()

    def test_existing_service_is_reused_without_ownership_or_process_start(self):
        process_factory = unittest.mock.Mock()
        adapter = MacOSInstallerAdapter(
            ollama_client=FakeOllama((OllamaResponse("present"),)),
            process_factory=process_factory,
        )
        action = InstallAction(
            "ollama.service.start_temp",
            ActionType.START_TEMPORARY_SERVICE,
            ("ollama.service",),
            confirmation_type=ConfirmationType.INDIVIDUAL,
            description_key="test.service.start",
            service_endpoint=ENDPOINT,
        )
        registered = []
        result = self.execute(
            adapter,
            action,
            ExecutionContext(Path.cwd()),
            register=registered.append,
        )
        self.assertEqual(result.status, ActionStatus.SUCCESS)
        self.assertEqual(registered, [])
        process_factory.assert_not_called()
        verify = InstallAction(
            "ollama.service.verify",
            ActionType.VERIFY,
            ("ollama.service",),
            description_key="test.service.verify",
            service_endpoint=ENDPOINT,
        )
        verified = self.execute(adapter, verify, ExecutionContext(Path.cwd()))
        self.assertEqual(verified.status, ActionStatus.SUCCESS)
        self.assertEqual(verified.satisfied_check_ids, ("ollama.service",))
        process_factory.assert_not_called()

    def test_existing_https_path_endpoint_is_reused_without_retargeting(self):
        endpoint = "https://[::1]:11443/custom/ollama"
        process_factory = unittest.mock.Mock()
        client = FakeOllama((OllamaResponse("present", ()),))
        adapter = MacOSInstallerAdapter(
            ollama_client=client, process_factory=process_factory
        )
        action = InstallAction(
            "ollama.service.start_temp",
            ActionType.START_TEMPORARY_SERVICE,
            ("ollama.service",),
            confirmation_type=ConfirmationType.INDIVIDUAL,
            description_key="test.service.start",
            service_endpoint=endpoint,
        )
        owned = []
        result = self.execute(
            adapter,
            action,
            ExecutionContext(Path.cwd()),
            register=owned.append,
        )
        self.assertEqual(result.status, ActionStatus.SUCCESS)
        self.assertEqual(owned, [])
        process_factory.assert_not_called()

    def test_http_probe_unknown_state_never_starts_temporary_service(self):
        process_factory = unittest.mock.Mock()
        action = InstallAction(
            "ollama.service.start_temp",
            ActionType.START_TEMPORARY_SERVICE,
            ("ollama.service",),
            confirmation_type=ConfirmationType.INDIVIDUAL,
            description_key="test.service.start",
            service_endpoint=ENDPOINT,
        )
        result = self.execute(
            MacOSInstallerAdapter(
                ollama_client=FakeOllama((OllamaResponse("unknown"),)),
                process_factory=process_factory,
            ),
            action,
            ExecutionContext(Path.cwd()),
        )
        self.assertEqual(result.status, ActionStatus.FAILED)
        self.assertEqual(result.error_code, "installer.ollama_probe_invalid")
        process_factory.assert_not_called()

    def test_start_registers_owned_process_before_readiness_and_uses_filtered_env(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            executable = root / "ollama"
            executable.touch(mode=0o700)
            process = FakeProcess()
            process_factory = unittest.mock.Mock(return_value=process)
            adapter = MacOSInstallerAdapter(
                ollama_client=FakeOllama(
                    (OllamaResponse("unavailable"), OllamaResponse("present"))
                ),
                process_factory=process_factory,
            )
            action = InstallAction(
                "ollama.service.start_temp",
                ActionType.START_TEMPORARY_SERVICE,
                ("ollama.service",),
                confirmation_type=ConfirmationType.INDIVIDUAL,
                description_key="test.service.start",
                service_endpoint=ENDPOINT,
            )
            registered = []
            context = ExecutionContext(root, ollama_path=executable)
            with (
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    return_value=CheckResult(
                        "ollama.installed", "provider", Status.PASS, "ok"
                    ),
                ),
                patch.object(adapter, "_process_owns_endpoint", return_value=True),
            ):
                result = self.execute(
                    adapter, action, context, register=registered.append
                )
            self.assertEqual(result.status, ActionStatus.SUCCESS)
            self.assertEqual(len(registered), 1)
            self.assertEqual(registered[0].endpoint, "http://127.0.0.1:11434")
            call = process_factory.call_args
            self.assertEqual(call.args[0], [str(executable), "serve"])
            self.assertEqual(call.kwargs["env"]["OLLAMA_HOST"], "127.0.0.1:11434")
            self.assertNotIn("OPENAI_API_KEY", call.kwargs["env"])
            self.assertIs(call.kwargs["shell"], False)
            self.assertIs(call.kwargs["start_new_session"], True)

    def test_http_endpoint_without_port_is_not_rebound_to_ollama_default(self):
        process_factory = unittest.mock.Mock()
        action = InstallAction(
            "ollama.service.start_temp",
            ActionType.START_TEMPORARY_SERVICE,
            ("ollama.service",),
            confirmation_type=ConfirmationType.INDIVIDUAL,
            description_key="test.service.start",
            service_endpoint="http://localhost",
        )
        adapter = MacOSInstallerAdapter(
            ollama_client=FakeOllama((OllamaResponse("unavailable"),)),
            process_factory=process_factory,
        )
        result = self.execute(adapter, action, ExecutionContext(Path.cwd()))
        self.assertEqual(result.status, ActionStatus.FAILED)
        self.assertEqual(result.error_code, "installer.ollama_start_unsupported")
        process_factory.assert_not_called()

    def test_http_url_canonicalization_preserves_implicit_and_explicit_ports(self):
        client = OllamaHTTPClient()
        self.assertEqual(
            client._url("http://localhost", "/api/tags"),
            "http://127.0.0.1/api/tags",
        )
        self.assertEqual(
            client._url("http://127.0.0.1:23456", "/api/tags"),
            "http://127.0.0.1:23456/api/tags",
        )
        self.assertEqual(
            client._url("http://[::1]:23456", "/api/tags"),
            "http://[::1]:23456/api/tags",
        )

    def test_readiness_requires_lsof_listener_for_the_owned_pid_and_target(self):
        class Runner:
            def __init__(self, stdout):
                self.stdout = stdout

            def run(self, *_args, **_kwargs):
                return InstallCommandResult(0, stdout=self.stdout)

        adapter = MacOSInstallerAdapter(runner=Runner("p445566\nn127.0.0.1:11434\n"))
        process = FakeProcess()
        with patch("setup_cli.installation.macos.Path.is_file", return_value=True):
            self.assertTrue(
                adapter._process_owns_endpoint(
                    process, ENDPOINT, ExecutionContext(Path.cwd())
                )
            )
            self.assertFalse(
                adapter._process_owns_endpoint(
                    process,
                    "http://127.0.0.1:11435",
                    ExecutionContext(Path.cwd()),
                )
            )
        self.assertIsNone(_parse_lsof_listener("*:11434 (LISTEN)"))

    def test_custom_port_and_ipv6_are_bound_without_endpoint_substitution(self):
        cases = (
            ("http://127.0.0.1:23456", "127.0.0.1:23456"),
            ("http://[::1]:23456", "[::1]:23456"),
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            executable = self._write_tool(
                root / "ollama", 'echo "ollama version 0.5.0"'
            )
            for endpoint, expected_host in cases:
                with self.subTest(endpoint=endpoint):
                    process = FakeProcess()
                    adapter = MacOSInstallerAdapter(
                        ollama_client=FakeOllama(
                            (OllamaResponse("unavailable"), OllamaResponse("present"))
                        ),
                        process_factory=unittest.mock.Mock(return_value=process),
                    )
                    action = InstallAction(
                        "ollama.service.start_temp",
                        ActionType.START_TEMPORARY_SERVICE,
                        ("ollama.service",),
                        confirmation_type=ConfirmationType.INDIVIDUAL,
                        description_key="test.service.start",
                        service_endpoint=endpoint,
                    )
                    with (
                        patch(
                            "setup_cli.installation.macos._inspect_tool",
                            return_value=CheckResult(
                                "ollama.installed", "provider", Status.PASS, "ok"
                            ),
                        ),
                        patch.object(
                            adapter, "_process_owns_endpoint", return_value=True
                        ),
                    ):
                        result = self.execute(
                            adapter,
                            action,
                            ExecutionContext(root, ollama_path=executable),
                        )
                    self.assertEqual(result.status, ActionStatus.SUCCESS)
                    self.assertEqual(
                        adapter._process_factory.call_args.kwargs["env"]["OLLAMA_HOST"],
                        expected_host,
                    )

    def test_readiness_rejects_api_response_not_owned_by_started_process(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            executable = self._write_tool(
                root / "ollama", 'echo "ollama version 0.5.0"'
            )
            process = FakeProcess()

            class RacedService(FakeOllama):
                def tags(self, endpoint):
                    response = super().tags(endpoint)
                    if response.state == "present":
                        process.returncode = 0
                    return response

            adapter = MacOSInstallerAdapter(
                ollama_client=RacedService(
                    (OllamaResponse("unavailable"), OllamaResponse("present"))
                ),
                process_factory=unittest.mock.Mock(return_value=process),
            )
            action = InstallAction(
                "ollama.service.start_temp",
                ActionType.START_TEMPORARY_SERVICE,
                ("ollama.service",),
                confirmation_type=ConfirmationType.INDIVIDUAL,
                description_key="test.service.start",
                service_endpoint=ENDPOINT,
            )
            registered = []
            with patch(
                "setup_cli.installation.macos._inspect_tool",
                return_value=CheckResult(
                    "ollama.installed", "provider", Status.PASS, "ok"
                ),
            ):
                result = self.execute(
                    adapter,
                    action,
                    ExecutionContext(root, ollama_path=executable),
                    register=registered.append,
                )
            self.assertEqual(result.status, ActionStatus.FAILED)
            self.assertEqual(result.error_code, "installer.ollama_start_failed")
            self.assertEqual(len(registered), 1)

    def test_cancel_after_service_registration_preserves_cleanup_handle(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            executable = root / "ollama"
            executable.touch(mode=0o700)
            cancellation = CancellationToken()
            process = FakeProcess()

            def start_process(*_args, **_kwargs):
                cancellation.cancel()
                return process

            adapter = MacOSInstallerAdapter(
                ollama_client=FakeOllama((OllamaResponse("unavailable"),)),
                process_factory=start_process,
            )
            start = InstallAction(
                "ollama.service.start_temp",
                ActionType.START_TEMPORARY_SERVICE,
                ("ollama.service",),
                confirmation_type=ConfirmationType.INDIVIDUAL,
                description_key="test.service.start",
                service_endpoint=ENDPOINT,
            )
            registered = []
            with patch(
                "setup_cli.installation.macos._inspect_tool",
                return_value=CheckResult(
                    "ollama.installed", "provider", Status.PASS, "ok"
                ),
            ):
                start_result = self.execute(
                    adapter,
                    start,
                    ExecutionContext(root, ollama_path=executable),
                    cancellation=cancellation,
                    register=registered.append,
                )
            self.assertEqual(start_result.status, ActionStatus.CANCELLED)
            self.assertEqual(len(registered), 1)
            self.assertIsInstance(registered[0], OwnedOllamaProcess)
            stop = InstallAction(
                "ollama.service.stop_temp",
                ActionType.STOP_TEMPORARY_SERVICE,
                depends_on=(start.action_id,),
                condition=ActionCondition.IF_ACTION_STARTED,
                condition_action_id=start.action_id,
                dependency_policy=DependencyPolicy.REQUIRE_COMPLETION,
                service_endpoint=ENDPOINT,
                description_key="test.service.stop",
            )
            with patch(
                "setup_cli.installation.command._terminate_process_group",
                return_value=True,
            ) as cleanup:
                stop_result = self.execute(
                    adapter,
                    stop,
                    ExecutionContext(root, ollama_path=executable),
                    owned_resources=(OwnedResource(start.action_id, registered[0]),),
                )
            self.assertEqual(stop_result.status, ActionStatus.SUCCESS)
            cleanup.assert_called_once_with(process, process.pid)

    def test_occupied_endpoint_does_not_start_or_kill_a_service(self):
        process_factory = unittest.mock.Mock()
        action = InstallAction(
            "ollama.service.start_temp",
            ActionType.START_TEMPORARY_SERVICE,
            ("ollama.service",),
            confirmation_type=ConfirmationType.INDIVIDUAL,
            description_key="test.service.start",
            service_endpoint=ENDPOINT,
        )
        registered = []
        result = self.execute(
            MacOSInstallerAdapter(
                ollama_client=FakeOllama((OllamaResponse("occupied"),)),
                process_factory=process_factory,
            ),
            action,
            ExecutionContext(Path.cwd()),
            register=registered.append,
        )
        self.assertEqual(result.status, ActionStatus.FAILED)
        self.assertEqual(result.error_code, "installer.ollama_endpoint_occupied")
        process_factory.assert_not_called()
        self.assertEqual(registered, [])

    def test_stop_only_uses_matching_owned_handle(self):
        process = FakeProcess()
        handle = OwnedOllamaProcess(process, ENDPOINT, process.pid)
        handle.mark_registered()
        action = InstallAction(
            "ollama.service.stop_temp",
            ActionType.STOP_TEMPORARY_SERVICE,
            depends_on=("ollama.service.start_temp",),
            confirmation_type=ConfirmationType.NONE,
            description_key="test.service.stop",
            condition=ActionCondition.IF_ACTION_STARTED,
            condition_action_id="ollama.service.start_temp",
            dependency_policy=DependencyPolicy.REQUIRE_COMPLETION,
            service_endpoint=ENDPOINT,
        )
        resource = OwnedResource("ollama.service.start_temp", handle)
        with patch(
            "setup_cli.installation.command._terminate_process_group", return_value=True
        ) as stop:
            result = self.execute(
                MacOSInstallerAdapter(),
                action,
                ExecutionContext(Path.cwd()),
                owned_resources=(resource,),
            )
        self.assertEqual(result.status, ActionStatus.SUCCESS)
        stop.assert_called_once_with(process, process.pid)

    def test_stop_rejects_handle_without_executor_registration(self):
        process = FakeProcess()
        handle = OwnedOllamaProcess(process, ENDPOINT, process.pid)
        action = InstallAction(
            "ollama.service.stop_temp",
            ActionType.STOP_TEMPORARY_SERVICE,
            depends_on=("ollama.service.start_temp",),
            condition=ActionCondition.IF_ACTION_STARTED,
            condition_action_id="ollama.service.start_temp",
            dependency_policy=DependencyPolicy.REQUIRE_COMPLETION,
            description_key="test.service.stop",
            service_endpoint=ENDPOINT,
        )
        with patch(
            "setup_cli.installation.command._terminate_process_group",
            return_value=True,
        ) as stop:
            result = self.execute(
                MacOSInstallerAdapter(),
                action,
                ExecutionContext(Path.cwd()),
                owned_resources=(OwnedResource("ollama.service.start_temp", handle),),
            )
        self.assertEqual(result.status, ActionStatus.FAILED)
        self.assertEqual(result.error_code, "installer.ollama_ownership_invalid")
        stop.assert_not_called()

    def test_cleanup_failure_is_not_reported_as_success(self):
        process = FakeProcess()
        handle = OwnedOllamaProcess(process, ENDPOINT, process.pid)
        handle.mark_registered()
        action = InstallAction(
            "ollama.service.stop_temp",
            ActionType.STOP_TEMPORARY_SERVICE,
            depends_on=("ollama.service.start_temp",),
            condition=ActionCondition.IF_ACTION_STARTED,
            condition_action_id="ollama.service.start_temp",
            dependency_policy=DependencyPolicy.REQUIRE_COMPLETION,
            description_key="test.service.stop",
            service_endpoint=ENDPOINT,
        )
        with patch(
            "setup_cli.installation.command._terminate_process_group",
            return_value=False,
        ) as stop:
            result = self.execute(
                MacOSInstallerAdapter(),
                action,
                ExecutionContext(Path.cwd()),
                owned_resources=(OwnedResource("ollama.service.start_temp", handle),),
            )
        self.assertEqual(result.status, ActionStatus.FAILED)
        self.assertEqual(result.error_code, "installer.ollama_cleanup_failed")
        stop.assert_called_once_with(process, process.pid)

    def test_pull_reader_cleanup_failure_is_not_downgraded_to_cancellation(self):
        token = CancellationToken()

        class ReaderCleanupFailure(FakeOllama):
            def pull(self, *_args, **_kwargs):
                token.cancel()
                return "reader_cleanup_failed"

        action = InstallAction(
            "model.chat.download",
            ActionType.DOWNLOAD,
            ("ollama.chat_model",),
            confirmation_type=ConfirmationType.INDIVIDUAL,
            description_key="test.model.download",
            condition=ActionCondition.IF_CHECKS_FAIL,
            condition_check_ids=("ollama.chat_model",),
            condition_source_action_ids=("model.chat.verify",),
            model_name="llama3",
            service_endpoint=ENDPOINT,
        )
        result = self.execute(
            MacOSInstallerAdapter(
                ollama_client=ReaderCleanupFailure((OllamaResponse("present", ()),))
            ),
            action,
            ExecutionContext(Path.cwd()),
            cancellation=token,
        )
        self.assertEqual(result.status, ActionStatus.FAILED)
        self.assertEqual(result.error_code, "installer.ollama_stream_cleanup_failed")

    def test_model_probe_distinguishes_present_missing_and_unknown(self):
        for response, expected, check_evidence in (
            (OllamaResponse("present", ("llama3:latest",)), ActionStatus.SUCCESS, True),
            (OllamaResponse("present", ()), ActionStatus.SUCCESS, False),
            (OllamaResponse("unknown"), ActionStatus.FAILED, False),
        ):
            action = InstallAction(
                "model.chat.verify",
                ActionType.VERIFY,
                ("ollama.chat_model",),
                required=False,
                description_key="test.model.verify",
                model_name="llama3",
                service_endpoint=ENDPOINT,
            )
            result = self.execute(
                MacOSInstallerAdapter(ollama_client=FakeOllama((response,))),
                action,
                ExecutionContext(Path.cwd()),
            )
            self.assertEqual(result.status, expected)
            if expected == ActionStatus.SUCCESS:
                self.assertEqual(bool(result.satisfied_check_ids), check_evidence)
                self.assertEqual(
                    result.condition_evidence[0].outcome,
                    ConditionOutcome.PRESENT
                    if check_evidence
                    else ConditionOutcome.MISSING,
                )

    def test_conditional_download_rechecks_target_and_verifies_after_stream(self):
        action = InstallAction(
            "model.chat.download",
            ActionType.DOWNLOAD,
            ("ollama.chat_model",),
            confirmation_type=ConfirmationType.INDIVIDUAL,
            description_key="test.model.download",
            condition=ActionCondition.IF_CHECKS_FAIL,
            condition_check_ids=("ollama.chat_model",),
            condition_source_action_ids=("model.chat.verify",),
            model_name="llama3:8b",
            service_endpoint=ENDPOINT,
        )
        client = FakeOllama(
            (OllamaResponse("present", ()), OllamaResponse("present", ("llama3:8b",)))
        )
        progress = []
        result = self.execute(
            MacOSInstallerAdapter(ollama_client=client),
            action,
            ExecutionContext(Path.cwd()),
            on_progress=progress.append,
        )
        self.assertEqual(result.status, ActionStatus.SUCCESS)
        self.assertEqual(client.pull_calls, [(ENDPOINT, "llama3:8b")])
        self.assertEqual(progress[0].completed, None)
        self.assertEqual(progress[0].total, None)
        self.assertEqual(progress[0].eta_seconds, None)

    def test_download_race_skip_is_not_misreported_as_a_completed_pull(self):
        probe = InstallAction(
            "model.chat.verify",
            ActionType.VERIFY,
            ("ollama.chat_model",),
            description_key="test.model.verify",
            model_name="llama3:8b",
            service_endpoint=ENDPOINT,
        )
        download = InstallAction(
            "model.chat.download",
            ActionType.DOWNLOAD,
            ("ollama.chat_model",),
            depends_on=(probe.action_id,),
            confirmation_type=ConfirmationType.INDIVIDUAL,
            description_key="test.model.download",
            condition=ActionCondition.IF_CHECKS_FAIL,
            condition_check_ids=("ollama.chat_model",),
            condition_source_action_ids=(probe.action_id,),
            model_name="llama3:8b",
            service_endpoint=ENDPOINT,
        )
        plan = InstallationPlan(
            SetupMode.QUICK,
            "macos-arm64",
            True,
            (probe, download),
        )
        client = FakeOllama((OllamaResponse("present", ("llama3:8b",)),))
        adapter_result = self.execute(
            MacOSInstallerAdapter(ollama_client=client),
            download,
            ExecutionContext(Path.cwd()),
        )
        self.assertEqual(adapter_result.status, ActionStatus.SKIPPED)
        self.assertEqual(client.pull_calls, [])
        evidence = ConditionEvidence(
            "ollama.chat_model",
            ConditionOutcome.MISSING,
            model_name="llama3:8b",
            service_endpoint=ENDPOINT,
        )
        present_evidence = ConditionEvidence(
            "ollama.chat_model",
            ConditionOutcome.PRESENT,
            model_name="llama3:8b",
            service_endpoint=ENDPOINT,
        )
        source_result = ActionResult(
            probe.action_id,
            ActionStatus.SUCCESS,
            "executor.action.succeeded",
            condition_evidence=(evidence,),
        )
        safe_skip = ActionResult(
            download.action_id,
            ActionStatus.SKIPPED,
            "executor.action.skipped",
            condition_was_met=False,
            condition_evidence=adapter_result.condition_evidence,
        )
        result = InstallationResult(
            InstallationStatus.INCOMPLETE,
            plan,
            (source_result, safe_skip),
            False,
        )
        self.assertEqual(result.exit_code.name, "INCOMPLETE")
        self.assertEqual(safe_skip.condition_evidence[0], present_evidence)
        with self.assertRaises(ValueError):
            InstallationResult(
                InstallationStatus.INCOMPLETE,
                plan,
                (
                    source_result,
                    replace(safe_skip, condition_evidence=()),
                ),
                False,
            )

    def test_download_does_not_run_without_confirmed_missing_service_state(self):
        action = InstallAction(
            "model.embedding.download",
            ActionType.DOWNLOAD,
            ("ollama.embedding_model",),
            confirmation_type=ConfirmationType.INDIVIDUAL,
            description_key="test.model.download",
            condition=ActionCondition.IF_CHECKS_FAIL,
            condition_check_ids=("ollama.embedding_model",),
            condition_source_action_ids=("model.embedding.verify",),
            model_name="nomic-embed-text",
            service_endpoint=ENDPOINT,
        )
        client = FakeOllama((OllamaResponse("unknown"),))
        result = self.execute(
            MacOSInstallerAdapter(ollama_client=client),
            action,
            ExecutionContext(Path.cwd()),
        )
        self.assertEqual(result.status, ActionStatus.FAILED)
        self.assertEqual(client.pull_calls, [])

    def test_download_race_present_is_skipped_and_post_probe_failure_is_not_missing(
        self,
    ):
        action = InstallAction(
            "model.chat.download",
            ActionType.DOWNLOAD,
            ("ollama.chat_model",),
            confirmation_type=ConfirmationType.INDIVIDUAL,
            description_key="test.model.download",
            condition=ActionCondition.IF_CHECKS_FAIL,
            condition_check_ids=("ollama.chat_model",),
            condition_source_action_ids=("model.chat.verify",),
            model_name="llama3:8b",
            service_endpoint=ENDPOINT,
        )
        client = FakeOllama((OllamaResponse("present", ("llama3:8b",)),))
        skipped = self.execute(
            MacOSInstallerAdapter(ollama_client=client),
            action,
            ExecutionContext(Path.cwd()),
        )
        self.assertEqual(skipped.status, ActionStatus.SKIPPED)
        self.assertEqual(
            skipped.condition_evidence[0].outcome, ConditionOutcome.PRESENT
        )
        self.assertEqual(client.pull_calls, [])

        for final_state, error_code in (
            (OllamaResponse("present", ()), "installer.ollama_model_missing"),
            (OllamaResponse("unavailable"), "installer.ollama_service_unavailable"),
            (OllamaResponse("invalid"), "installer.ollama_probe_invalid"),
        ):
            with self.subTest(state=final_state.state):
                post_client = FakeOllama((OllamaResponse("present", ()), final_state))
                post_client.pull_result = "success"
                result = self.execute(
                    MacOSInstallerAdapter(ollama_client=post_client),
                    action,
                    ExecutionContext(Path.cwd()),
                )
                self.assertEqual(result.status, ActionStatus.FAILED)
                self.assertEqual(result.error_code, error_code)

    def test_cancelled_pull_is_not_started_or_verified_successfully(self):
        action = InstallAction(
            "model.embedding.download",
            ActionType.DOWNLOAD,
            ("ollama.embedding_model",),
            confirmation_type=ConfirmationType.INDIVIDUAL,
            description_key="test.model.download",
            condition=ActionCondition.IF_CHECKS_FAIL,
            condition_check_ids=("ollama.embedding_model",),
            condition_source_action_ids=("model.embedding.verify",),
            model_name="nomic-embed-text",
            service_endpoint=ENDPOINT,
        )
        token = CancellationToken()
        token.cancel()
        client = FakeOllama((OllamaResponse("present", ()),))
        cancelled = self.execute(
            MacOSInstallerAdapter(ollama_client=client),
            action,
            ExecutionContext(Path.cwd()),
            cancellation=token,
        )
        self.assertEqual(cancelled.status, ActionStatus.CANCELLED)
        self.assertEqual(client.pull_calls, [])

        during_recheck = CancellationToken()

        class CancelOnTags(FakeOllama):
            def tags(self, _endpoint):
                during_recheck.cancel()
                return OllamaResponse("present", ())

        result = self.execute(
            MacOSInstallerAdapter(ollama_client=CancelOnTags()),
            action,
            ExecutionContext(Path.cwd()),
            cancellation=during_recheck,
        )
        self.assertEqual(result.status, ActionStatus.CANCELLED)

    def test_embedding_dimension_requires_actual_vector_match(self):
        action = InstallAction(
            "embedding.dimension.verify",
            ActionType.VERIFY,
            description_key="test.dimension.verify",
            description_params={"embedding_dimension": "768"},
            model_name="nomic-embed-text",
            service_endpoint=ENDPOINT,
            verification_ids=("embedding.dimension",),
        )
        for actual, expected_status in (
            (768, ActionStatus.SUCCESS),
            (1024, ActionStatus.FAILED),
            (None, ActionStatus.FAILED),
        ):
            result = self.execute(
                MacOSInstallerAdapter(ollama_client=FakeOllama(dimension=actual)),
                action,
                ExecutionContext(Path.cwd()),
            )
            self.assertEqual(result.status, expected_status)
            self.assertEqual(
                result.satisfied_verification_ids,
                ("embedding.dimension",)
                if expected_status == ActionStatus.SUCCESS
                else (),
            )

    def test_http_client_parses_bounded_tags_and_pull_stream(self):
        tags = io.BytesIO(b'{"models":[{"name":"llama3:latest"}]}')
        pull = io.BytesIO(
            b'{"status":"pulling layer","completed":1,"total":2}\n{"status":"success"}\n'
        )
        with patch(
            "setup_cli.installation.ollama.open_without_redirect",
            return_value=tags,
        ):
            client = OllamaHTTPClient()
            self.assertEqual(
                client.tags(ENDPOINT), OllamaResponse("present", ("llama3:latest",))
            )
        with _fake_pull_transport(pull):
            self.assertEqual(
                client.pull(
                    ENDPOINT, "llama3", CancellationToken(), "model.chat.download", None
                ),
                "success",
            )

    def test_http_client_rejects_malformed_or_invalid_embedding_responses(self):
        malformed = io.BytesIO(b"not-json")
        empty_vector = io.BytesIO(b'{"embeddings":[[]]}')
        with patch(
            "setup_cli.installation.ollama.open_without_redirect",
            side_effect=(malformed, empty_vector),
        ):
            client = OllamaHTTPClient()
            self.assertEqual(client.tags(ENDPOINT).state, "invalid")
            self.assertIsNone(client.embedding_dimension(ENDPOINT, "nomic-embed-text"))

    def test_embedding_probe_rejects_oversized_and_truncated_json(self):
        for raw in (b"{", b" " * 1_000_001):
            with (
                self.subTest(size=len(raw)),
                patch(
                    "setup_cli.installation.ollama.open_without_redirect",
                    return_value=io.BytesIO(raw),
                ),
            ):
                self.assertIsNone(
                    OllamaHTTPClient().embedding_dimension(ENDPOINT, "nomic-embed-text")
                )

    def test_http_client_bounds_tags_and_rejects_truncated_or_oversized_pull(self):
        oversized_tags = io.BytesIO(b" " * 1_000_001)
        truncated_pull = io.BytesIO(b'{"status":"pulling layer"}\n')
        with patch(
            "setup_cli.installation.ollama.open_without_redirect",
            return_value=oversized_tags,
        ):
            client = OllamaHTTPClient()
            self.assertEqual(client.tags(ENDPOINT).state, "invalid")
        with _fake_pull_transport(truncated_pull):
            self.assertEqual(
                client.pull(
                    ENDPOINT,
                    "llama3",
                    CancellationToken(),
                    "model.chat.download",
                    None,
                ),
                "invalid",
            )
        with _fake_pull_transport(io.BytesIO(b" " * (64 * 1024 + 1) + b"\n")):
            self.assertEqual(
                client.pull(
                    ENDPOINT, "llama3", CancellationToken(), "model.chat.download", None
                ),
                "invalid",
            )

    def test_model_identity_and_tags_reject_ambiguous_lists(self):
        self.assertTrue(model_is_present(("llama3:latest",), "llama3"))
        self.assertFalse(model_is_present(("llama3:8b",), "llama3:70b"))
        self.assertFalse(model_is_present(("other/llama3:latest",), "llama3"))
        self.assertTrue(model_is_present(("llama3", "llama3:latest"), "llama3"))
        responses = (
            io.BytesIO(b'{"models":[]}'),
            io.BytesIO(b'{"error":"private server detail","models":[]}'),
            io.BytesIO(b'{"models":[{"name":" "}]}'),
            io.BytesIO(b'{"models":[{"name":"llama3"},{"name":"llama3:latest"}]}'),
            io.BytesIO(b'{"models":[]} trailing'),
        )
        with patch(
            "setup_cli.installation.ollama.open_without_redirect",
            side_effect=responses,
        ):
            client = OllamaHTTPClient()
            self.assertEqual(client.tags(ENDPOINT), OllamaResponse("present", ()))
            self.assertEqual(client.tags(ENDPOINT).state, "invalid")
            self.assertEqual(client.tags(ENDPOINT).state, "invalid")
            self.assertEqual(client.tags(ENDPOINT).state, "invalid")

    def test_tags_error_with_empty_models_is_invalid_and_never_pulls(self):
        server = _ChunkedPullServer(
            tags_payload={"error": "private detail", "models": []}
        )

        class TrackingClient(OllamaHTTPClient):
            pull_called = False

            def pull(self, *_args, **_kwargs):
                self.pull_called = True
                return "success"

        client = TrackingClient()
        action = InstallAction(
            "model.embedding.download",
            ActionType.DOWNLOAD,
            ("ollama.embedding_model",),
            confirmation_type=ConfirmationType.INDIVIDUAL,
            description_key="test.model.download",
            condition=ActionCondition.IF_CHECKS_FAIL,
            condition_check_ids=("ollama.embedding_model",),
            condition_source_action_ids=("model.embedding.verify",),
            model_name="nomic-embed-text",
            service_endpoint=server.endpoint,
        )
        try:
            result = self.execute(
                MacOSInstallerAdapter(ollama_client=client),
                action,
                ExecutionContext(Path.cwd()),
            )
            self.assertEqual(result.status, ActionStatus.FAILED)
            self.assertFalse(client.pull_called)
            self.assertNotIn("private detail", repr(result))
        finally:
            server.close()

    def test_pull_requires_clean_terminal_success_and_valid_events(self):
        cases = (
            (b'{"status":"pulling"}\n', "invalid"),
            (b'{"status":"success"}\n{"status":"later"}\n', "invalid"),
            (b'{"status":"success"}\n{bad}\n', "invalid"),
            (b'{"error":"server detail"}\n', "failed"),
            (b'{"status":"pulling","completed":true}\n', "invalid"),
            (b'{"status":"pulling","completed":9223372036854775808}\n', "invalid"),
            (b'{"status":"success"}\n', "success"),
        )
        for stream, expected in cases:
            with (
                self.subTest(expected=expected, stream=stream[:30]),
                _fake_pull_transport(io.BytesIO(stream)),
            ):
                self.assertEqual(
                    OllamaHTTPClient().pull(
                        ENDPOINT,
                        "llama3",
                        CancellationToken(),
                        "model.chat.download",
                        None,
                    ),
                    expected,
                )

    def test_truncated_content_length_rejects_terminal_pull_success(self):
        terminal = b'{"status":"success"}\n'
        server = _ChunkedPullServer([terminal], content_length=len(terminal) + 12)
        try:
            outcome = OllamaHTTPClient().pull(
                server.endpoint,
                "llama3",
                CancellationToken(),
                "model.chat.download",
                None,
            )
            self.assertNotEqual(outcome, "success")
        finally:
            server.close()

    def test_real_http_chunked_pull_survives_stall_longer_than_poll_interval(self):
        server = _ChunkedPullServer(
            [b'{"status":"pulling"}\n', 1.35, b'{"status":"success"}\n']
        )
        try:
            outcome = OllamaHTTPClient(pull_idle_timeout=3, pull_deadline=5).pull(
                server.endpoint,
                "llama3",
                CancellationToken(),
                "model.chat.download",
                None,
            )
            self.assertEqual(outcome, "success")
        finally:
            server.close()

    def test_real_http_chunked_pull_cancels_during_partial_record(self):
        server = _ChunkedPullServer([b'{"status":"pulling"', 5.0])
        cancellation = CancellationToken()
        outcomes = []
        client_thread = threading.Thread(
            target=lambda: outcomes.append(
                OllamaHTTPClient(pull_idle_timeout=6, pull_deadline=10).pull(
                    server.endpoint,
                    "llama3",
                    cancellation,
                    "model.chat.download",
                    None,
                )
            ),
            daemon=True,
        )
        client_thread.start()
        try:
            self.assertTrue(server.started.wait(2))
            started = time.monotonic()
            cancellation.cancel()
            client_thread.join(timeout=3)
            self.assertFalse(client_thread.is_alive())
            self.assertLess(time.monotonic() - started, 2.5)
            self.assertEqual(outcomes, ["cancelled"])
        finally:
            cancellation.cancel()
            server.close()
            client_thread.join(timeout=3)

    def test_real_http_chunked_pull_idle_deadline(self):
        server = _ChunkedPullServer([b'{"status":"pulling"}\n', 1.0])
        try:
            outcome = OllamaHTTPClient(pull_idle_timeout=0.35, pull_deadline=3).pull(
                server.endpoint,
                "llama3",
                CancellationToken(),
                "model.chat.download",
                None,
            )
            self.assertEqual(outcome, "idle_timeout")
        finally:
            server.close()

    def test_pull_rechecks_deadline_after_read_and_at_eof(self):
        now = [0.0]

        class LateResponse(io.BytesIO):
            def __init__(self, records):
                super().__init__()
                self.records = iter(records)

            def read1(self, _size=-1):
                now[0] += 2.0
                return next(self.records, b"")

            def close(self):
                pass

        for records in (
            (b'{"status":"success"}\n',),
            (b'{"status":"success"}\n', b""),
        ):
            with (
                self.subTest(records=records),
                _fake_pull_transport(LateResponse(records)),
            ):
                now[0] = 0.0
                result = OllamaHTTPClient(
                    clock=lambda: now[0], pull_deadline=1, pull_idle_timeout=10
                ).pull(
                    ENDPOINT,
                    "llama3",
                    CancellationToken(),
                    "model.chat.download",
                    None,
                )
                self.assertEqual(result, "overall_timeout")

    def test_pull_idle_and_overall_deadlines_are_distinct_and_bounded(self):
        now = [0.0]

        class IdleResponse(io.BytesIO):
            def read1(self, _size=-1):
                now[0] += 1.0
                raise TimeoutError()

        with _fake_pull_transport(IdleResponse()):
            client = OllamaHTTPClient(
                clock=lambda: now[0], pull_idle_timeout=2, pull_deadline=20
            )
            self.assertEqual(
                client.pull(
                    ENDPOINT, "llama3", CancellationToken(), "model.chat.download", None
                ),
                "idle_timeout",
            )

        with patch(
            "setup_cli.installation.ollama.http.client.HTTPConnection",
            side_effect=TimeoutError(),
        ):
            self.assertEqual(
                OllamaHTTPClient().pull(
                    ENDPOINT,
                    "llama3",
                    CancellationToken(),
                    "model.chat.download",
                    None,
                ),
                "connect_timeout",
            )

    def test_pull_progress_is_rate_limited_and_indeterminate(self):
        now = [0.0]

        class EventResponse(io.BytesIO):
            events = iter(
                (
                    b'{"status":"layer 1","completed":1,"total":3}\n',
                    b'{"status":"layer 2","completed":2,"total":4}\n',
                    b'{"status":"layer 3","completed":3,"total":4}\n',
                    b'{"status":"success"}\n',
                )
            )

            def read1(self, _size=-1):
                now[0] += 0.4
                return next(self.events, b"")

        events = []
        with _fake_pull_transport(EventResponse()):
            outcome = OllamaHTTPClient(clock=lambda: now[0]).pull(
                ENDPOINT,
                "llama3",
                CancellationToken(),
                "model.chat.download",
                events.append,
            )
        self.assertEqual(outcome, "success")
        self.assertLessEqual(len(events), 2)
        self.assertTrue(events)
        for event in events:
            self.assertEqual(event.status, ActionStatus.RUNNING)
            self.assertIsNone(event.completed)
            self.assertIsNone(event.total)
            self.assertIsNone(event.percent_complete)
            self.assertIsNone(event.speed)
            self.assertIsNone(event.eta_seconds)

        now[0] = 0.0

        class TricklingResponse(io.BytesIO):
            def read1(self, _size=-1):
                now[0] += 1.0
                return b"x"

        with _fake_pull_transport(TricklingResponse()):
            client = OllamaHTTPClient(
                clock=lambda: now[0], pull_idle_timeout=20, pull_deadline=3
            )
            self.assertEqual(
                client.pull(
                    ENDPOINT, "llama3", CancellationToken(), "model.chat.download", None
                ),
                "overall_timeout",
            )

    def test_pull_cancellation_closes_response_and_limits_progress(self):
        cancellation = CancellationToken()

        class ClosingResponse(io.BytesIO):
            closed_by_context = False

            def read1(self, _size=-1):
                cancellation.cancel()
                return b'{"status":"pulling"}\n'

            def close(self):
                self.closed_by_context = True
                super().close()

        response = ClosingResponse()
        with _fake_pull_transport(response):
            outcome = OllamaHTTPClient().pull(
                ENDPOINT, "llama3", cancellation, "model.chat.download", None
            )
        self.assertEqual(outcome, "cancelled")
        self.assertTrue(response.closed_by_context)

        already_cancelled = CancellationToken()
        already_cancelled.cancel()
        with patch(
            "setup_cli.installation.ollama.http.client.HTTPConnection"
        ) as open_request:
            self.assertEqual(
                OllamaHTTPClient().pull(
                    ENDPOINT,
                    "llama3",
                    already_cancelled,
                    "model.chat.download",
                    None,
                ),
                "cancelled",
            )
        open_request.assert_not_called()

    def test_cancellation_after_terminal_event_wins_and_callback_error_closes_response(
        self,
    ):
        cancellation = CancellationToken()

        class ClosingResponse(io.BytesIO):
            closed_by_context = False

            def close(self):
                self.closed_by_context = True
                super().close()

        response = ClosingResponse(b'{"status":"success"}\n')
        with _fake_pull_transport(response):
            result = OllamaHTTPClient(clock=lambda: 10.0).pull(
                ENDPOINT,
                "llama3",
                cancellation,
                "model.chat.download",
                lambda _event: cancellation.cancel(),
            )
        self.assertEqual(result, "cancelled")
        self.assertTrue(response.closed_by_context)

        callback_response = ClosingResponse(b'{"status":"pulling"}\n')
        with (
            _fake_pull_transport(callback_response),
            self.assertRaises(RuntimeError),
        ):
            OllamaHTTPClient().pull(
                ENDPOINT,
                "llama3",
                CancellationToken(),
                "model.chat.download",
                lambda _event: (_ for _ in ()).throw(RuntimeError("safe test")),
            )
        self.assertTrue(callback_response.closed_by_context)

    def test_embedding_probe_validates_model_identity_and_vector_numbers(self):
        responses = (
            io.BytesIO(b'{"model":"nomic-embed-text","embeddings":[[0.1,0.2]]}'),
            io.BytesIO(b'{"model":"other-model","embeddings":[[0.1]]}'),
            io.BytesIO(b'{"error":"private detail","embeddings":[[0.1]]}'),
            io.BytesIO(b'{"embeddings":[[9223372036854775808]]}'),
            io.BytesIO(b'{"embeddings":[[NaN]]}'),
            io.BytesIO(b'{"embeddings":[[true]]}'),
            io.BytesIO(b'{"embeddings":[[0.1],[0.2]]}'),
        )
        with patch(
            "setup_cli.installation.ollama.open_without_redirect",
            side_effect=responses,
        ):
            client = OllamaHTTPClient()
            self.assertEqual(
                client.embedding_dimension(ENDPOINT, "nomic-embed-text"), 2
            )
            for _ in responses[1:]:
                self.assertIsNone(
                    client.embedding_dimension(ENDPOINT, "nomic-embed-text")
                )

    def test_embedding_probe_cancellation_after_response_does_not_return_dimension(
        self,
    ):
        cancellation = CancellationToken()

        class CancelOnRead(io.BytesIO):
            def read(self, size=-1):
                result = super().read(size)
                cancellation.cancel()
                return result

        with patch(
            "setup_cli.installation.ollama.open_without_redirect",
            return_value=CancelOnRead(b'{"embeddings":[[0.1]]}'),
        ):
            self.assertIsNone(
                OllamaHTTPClient().embedding_dimension(
                    ENDPOINT, "nomic-embed-text", cancellation
                )
            )

    def test_embedding_request_is_bound_to_authorized_model_and_fixed_input(self):
        requests = []

        def respond(request, **_kwargs):
            requests.append(request)
            return io.BytesIO(b'{"embeddings":[[0.1]]}')

        with patch(
            "setup_cli.installation.ollama.open_without_redirect", side_effect=respond
        ):
            dimension = OllamaHTTPClient().embedding_dimension(
                ENDPOINT, "custom/model:tag"
            )
        self.assertEqual(dimension, 1)
        self.assertEqual(requests[0].full_url, "http://127.0.0.1:11434/api/embed")
        body = json.loads(requests[0].data)
        self.assertEqual(body["model"], "custom/model:tag")
        self.assertEqual(body["input"], "setup_cli embedding dimension check")

    def test_final_verification_uses_matching_same_run_evidence(self):
        root, context, manager = self._final_verification_root()
        platform = {
            "operating_system": "Darwin",
            "architecture": "arm64",
            "supported": True,
        }
        checks = [
            CheckResult(
                check_id,
                "test",
                Status.PASS,
                "synthetic",
                required=check_id
                not in {"tool.homebrew", "service.api", "service.frontend"},
                detected_version={
                    "tool.node": "20.0.0",
                    "tool.pnpm": "10.33.0",
                    "tool.python": "3.13.0",
                }.get(check_id),
                model_name=(
                    "llama3"
                    if check_id == "ollama.chat_model"
                    else "nomic-embed-text"
                    if check_id == "ollama.embedding_model"
                    else None
                ),
            )
            for check_id in CHECK_IDS
        ]
        report = DoctorReport(platform, checks)
        options = PlannerOptions(
            configuration=ConfigurationFacts(
                state=ConfigurationState.VALID_OLLAMA,
                chat_model="llama3",
                embedding_model="nomic-embed-text",
                embedding_dimension=768,
                ollama_base_url=ENDPOINT,
                jwt_secret_validated=True,
            ),
            widget_bundle_present=True,
            bootstrap_ready=True,
        )
        planning = plan_installation(report, root, options)
        plan = planning.plan
        widget_source = next(
            item for item in plan.actions if "widget.bundle" in item.verification_ids
        )
        final_action = next(
            item for item in plan.actions if item.action_id == "installation.verify"
        )
        prior = (
            ActionResult(
                "ollama.service.verify",
                ActionStatus.SUCCESS,
                "ok",
                satisfied_check_ids=("ollama.service",),
                condition_evidence=(
                    ConditionEvidence(
                        "ollama.service",
                        ConditionOutcome.PRESENT,
                        service_endpoint=ENDPOINT,
                    ),
                ),
            ),
            ActionResult(
                "model.chat.final_verify",
                ActionStatus.SUCCESS,
                "ok",
                satisfied_check_ids=("ollama.chat_model",),
                condition_evidence=(
                    ConditionEvidence(
                        "ollama.chat_model",
                        ConditionOutcome.PRESENT,
                        model_name="llama3",
                        service_endpoint=ENDPOINT,
                    ),
                ),
            ),
            ActionResult(
                "model.embedding.final_verify",
                ActionStatus.SUCCESS,
                "ok",
                satisfied_check_ids=("ollama.embedding_model",),
                condition_evidence=(
                    ConditionEvidence(
                        "ollama.embedding_model",
                        ConditionOutcome.PRESENT,
                        model_name="nomic-embed-text",
                        service_endpoint=ENDPOINT,
                    ),
                ),
            ),
            ActionResult(
                widget_source.action_id,
                ActionStatus.SUCCESS,
                "ok",
                satisfied_verification_ids=("widget.bundle",),
            ),
            ActionResult(
                "embedding.dimension.verify",
                ActionStatus.SUCCESS,
                "ok",
                satisfied_verification_ids=("embedding.dimension",),
            ),
        )
        adapter = MacOSInstallerAdapter(
            diagnostics=lambda _context: (platform, checks),
            configuration_manager=manager,
            planning_result=planning,
        )
        result = self.execute(adapter, final_action, context, prior_results=prior)
        self.assertEqual(result.status, ActionStatus.SUCCESS)
        self.assertEqual(set(result.satisfied_check_ids), set(final_action.check_ids))
        self.assertEqual(
            set(result.satisfied_verification_ids),
            {"widget.bundle", "embedding.dimension"},
        )
        adapter._diagnostics = lambda _context: (platform, checks + [checks[0]])
        duplicated_check = self.execute(
            adapter, final_action, context, prior_results=prior
        )
        self.assertEqual(duplicated_check.status, ActionStatus.FAILED)
        adapter._diagnostics = lambda _context: (platform, checks[:-1])
        missing_check = self.execute(
            adapter, final_action, context, prior_results=prior
        )
        self.assertEqual(missing_check.status, ActionStatus.FAILED)
        adapter._diagnostics = lambda _context: (
            {**platform, "architecture": "x86_64", "supported": False},
            checks,
        )
        unsupported_platform = self.execute(
            adapter, final_action, context, prior_results=prior
        )
        self.assertEqual(unsupported_platform.status, ActionStatus.FAILED)
        adapter._diagnostics = lambda _context: (platform, checks)
        env_path = manager.config_path
        env_path.write_text(
            env_path.read_text(encoding="utf-8").replace(
                "DEFAULT_CHAT_MODEL=llama3", "DEFAULT_CHAT_MODEL=other-model"
            ),
            encoding="utf-8",
        )
        changed_config = self.execute(
            adapter, final_action, context, prior_results=prior
        )
        self.assertEqual(changed_config.status, ActionStatus.FAILED)

    def test_final_verification_rejects_missing_widget_and_post_probe_cancel(self):
        root, context, manager = self._final_verification_root()
        platform_info = {
            "operating_system": "Darwin",
            "architecture": "arm64",
            "supported": True,
        }
        checks = [
            CheckResult(
                check_id,
                "test",
                Status.PASS,
                "synthetic",
                required=check_id
                not in {"tool.homebrew", "service.api", "service.frontend"},
                detected_version={
                    "tool.node": "20.0.0",
                    "tool.pnpm": "10.33.0",
                    "tool.python": "3.13.0",
                }.get(check_id),
                model_name=(
                    "llama3"
                    if check_id == "ollama.chat_model"
                    else "nomic-embed-text"
                    if check_id == "ollama.embedding_model"
                    else None
                ),
            )
            for check_id in CHECK_IDS
        ]
        options = PlannerOptions(
            configuration=manager.inspect().facts,
            widget_bundle_present=True,
            bootstrap_ready=True,
        )
        planning = plan_installation(DoctorReport(platform_info, checks), root, options)
        action = next(
            item
            for item in planning.plan.actions
            if item.action_id == "installation.verify"
        )
        widget = next(
            item for item in planning.plan.actions if item.action_id == "widget.verify"
        )
        dimension = next(
            item
            for item in planning.plan.actions
            if item.action_id == "embedding.dimension.verify"
        )
        prior = (
            ActionResult(
                "ollama.service.verify",
                ActionStatus.SUCCESS,
                "ok",
                satisfied_check_ids=("ollama.service",),
                condition_evidence=(
                    ConditionEvidence(
                        "ollama.service",
                        ConditionOutcome.PRESENT,
                        service_endpoint=ENDPOINT,
                    ),
                ),
            ),
            ActionResult(
                "model.chat.final_verify",
                ActionStatus.SUCCESS,
                "ok",
                satisfied_check_ids=("ollama.chat_model",),
                condition_evidence=(
                    ConditionEvidence(
                        "ollama.chat_model",
                        ConditionOutcome.PRESENT,
                        model_name="llama3",
                        service_endpoint=ENDPOINT,
                    ),
                ),
            ),
            ActionResult(
                "model.embedding.final_verify",
                ActionStatus.SUCCESS,
                "ok",
                satisfied_check_ids=("ollama.embedding_model",),
                condition_evidence=(
                    ConditionEvidence(
                        "ollama.embedding_model",
                        ConditionOutcome.PRESENT,
                        model_name="nomic-embed-text",
                        service_endpoint=ENDPOINT,
                    ),
                ),
            ),
            ActionResult(
                widget.action_id,
                ActionStatus.SUCCESS,
                "ok",
                satisfied_verification_ids=("widget.bundle",),
            ),
            ActionResult(
                dimension.action_id,
                ActionStatus.SUCCESS,
                "ok",
                satisfied_verification_ids=("embedding.dimension",),
            ),
        )
        adapter = MacOSInstallerAdapter(
            diagnostics=lambda _context: (platform_info, checks),
            configuration_manager=manager,
            planning_result=planning,
        )
        (root / "apps" / "widget" / "dist" / "widget.js").unlink()
        missing_widget = self.execute(adapter, action, context, prior_results=prior)
        self.assertEqual(missing_widget.status, ActionStatus.FAILED)

        cancellation = CancellationToken()

        def cancel_after_diagnostics(_context):
            cancellation.cancel()
            return platform_info, checks

        adapter._diagnostics = cancel_after_diagnostics
        cancelled = self.execute(
            adapter, action, context, prior_results=prior, cancellation=cancellation
        )
        self.assertEqual(cancelled.status, ActionStatus.CANCELLED)

    def test_final_verification_rejects_mismatched_model_evidence(self):
        root, context, manager = self._final_verification_root()
        platform = {
            "operating_system": "Darwin",
            "architecture": "arm64",
            "supported": True,
        }
        checks = [
            CheckResult(
                check_id,
                "test",
                Status.PASS,
                "synthetic",
                required=check_id
                not in {"tool.homebrew", "service.api", "service.frontend"},
                detected_version={
                    "tool.node": "20.0.0",
                    "tool.pnpm": "10.33.0",
                    "tool.python": "3.13.0",
                }.get(check_id),
            )
            for check_id in CHECK_IDS
        ]
        options = PlannerOptions(
            configuration=ConfigurationFacts(
                state=ConfigurationState.VALID_OLLAMA,
                chat_model="llama3",
                embedding_model="nomic-embed-text",
                embedding_dimension=768,
                ollama_base_url=ENDPOINT,
                jwt_secret_validated=True,
            ),
            widget_bundle_present=True,
            bootstrap_ready=True,
        )
        report = DoctorReport(platform, checks)
        planning = plan_installation(report, root, options)
        widget_source = next(
            item
            for item in planning.plan.actions
            if "widget.bundle" in item.verification_ids
        )
        final_action = next(
            item
            for item in planning.plan.actions
            if item.action_id == "installation.verify"
        )
        prior = (
            ActionResult(
                "ollama.service.verify",
                ActionStatus.SUCCESS,
                "ok",
                satisfied_check_ids=("ollama.service",),
                condition_evidence=(
                    ConditionEvidence(
                        "ollama.service",
                        ConditionOutcome.PRESENT,
                        service_endpoint=ENDPOINT,
                    ),
                ),
            ),
            ActionResult(
                "model.chat.final_verify",
                ActionStatus.SUCCESS,
                "ok",
                satisfied_check_ids=("ollama.chat_model",),
                condition_evidence=(
                    ConditionEvidence(
                        "ollama.chat_model",
                        ConditionOutcome.PRESENT,
                        model_name="other-model",
                        service_endpoint=ENDPOINT,
                    ),
                ),
            ),
            ActionResult(
                "model.embedding.final_verify",
                ActionStatus.SUCCESS,
                "ok",
                satisfied_check_ids=("ollama.embedding_model",),
                condition_evidence=(
                    ConditionEvidence(
                        "ollama.embedding_model",
                        ConditionOutcome.PRESENT,
                        model_name="nomic-embed-text",
                        service_endpoint=ENDPOINT,
                    ),
                ),
            ),
            ActionResult(
                widget_source.action_id,
                ActionStatus.SUCCESS,
                "ok",
                satisfied_verification_ids=("widget.bundle",),
            ),
            ActionResult(
                "embedding.dimension.verify",
                ActionStatus.SUCCESS,
                "ok",
                satisfied_verification_ids=("embedding.dimension",),
            ),
        )
        adapter = MacOSInstallerAdapter(
            diagnostics=lambda _context: (platform, checks),
            configuration_manager=manager,
            planning_result=planning,
        )
        result = self.execute(adapter, final_action, context, prior_results=prior)
        self.assertEqual(result.status, ActionStatus.FAILED)
        self.assertEqual(result.error_code, "installer.final_verification_failed")

    @unittest.skipUnless(
        os.name == "posix",
        "Integration requires POSIX Homebrew layout and owned service process group",
    )
    def test_real_planner_executor_and_adapter_prepare_and_clean_temporary_service(
        self,
    ):
        with tempfile.TemporaryDirectory() as temporary:
            temp_root = Path(temporary)
            root = temp_root / "repo"
            (root / "apps" / "api").mkdir(parents=True)
            (root / "apps" / "widget" / "dist").mkdir(parents=True)
            (root / "apps" / "widget" / "dist" / "widget.js").write_bytes(b"bundle")
            repository = Path(__file__).resolve().parents[3]
            for relative in ("package.json", ".nvmrc", "apps/api/pyproject.toml"):
                destination = root / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(repository / relative, destination)
            brew_bin = temp_root / "bin"
            brew_name = "brew.exe" if os.name == "nt" else "brew"
            brew = self._write_tool(brew_bin / brew_name, 'echo "Homebrew 4.4.0"')
            prefix = temp_root / "opt" / "ollama"

            class BrewRunner:
                def __init__(self):
                    self.calls = []

                def run(self, executable, args, context, **_kwargs):
                    self.calls.append((executable, args))
                    if args == ("install", "ollama"):
                        OllamaPreparationTests._write_tool(
                            prefix / "bin" / "ollama", 'echo "ollama version 0.5.0"'
                        )
                        return InstallCommandResult(0)
                    if args == ("--prefix", "ollama"):
                        return InstallCommandResult(0, stdout=str(prefix))
                    return InstallCommandResult(1)

            brew_runner = BrewRunner()
            platform = {
                "operating_system": "Darwin",
                "architecture": "arm64",
                "supported": True,
            }
            statuses = {
                "ollama.installed": Status.FAIL,
                "ollama.service": Status.WARNING,
                "ollama.chat_model": Status.FAIL,
            }
            checks = [
                CheckResult(
                    check_id,
                    "test",
                    statuses.get(check_id, Status.PASS),
                    "synthetic",
                    required=check_id
                    not in {"tool.homebrew", "service.api", "service.frontend"},
                    detected_version={
                        "tool.node": "20.0.0",
                        "tool.pnpm": "10.33.0",
                        "tool.python": "3.13.0",
                    }.get(check_id),
                    model_name=(
                        "llama3"
                        if check_id == "ollama.chat_model"
                        else "nomic-embed-text"
                        if check_id == "ollama.embedding_model"
                        else None
                    ),
                )
                for check_id in CHECK_IDS
            ]
            report = DoctorReport(platform, checks)
            environment = {
                "JWT_SECRET": "synthetic-jwt-secret-" + "x" * 32,
                "DEFAULT_CHAT_PROVIDER": "ollama",
                "DEFAULT_CHAT_MODEL": "llama3",
                "DEFAULT_EMBEDDING_PROVIDER": "ollama",
                "DEFAULT_EMBEDDING_MODEL": "nomic-embed-text",
                "EMBEDDING_DIMENSIONS": "768",
                "OLLAMA_BASE_URL": ENDPOINT,
                "QUEUE_ENABLED": "false",
            }
            context = ExecutionContext(root, path_entries=(brew_bin,))
            configuration_manager = ConfigurationManager(context, environ=environment)
            configuration_facts = configuration_manager.inspect().facts
            options = PlannerOptions(
                configuration=configuration_facts,
                widget_bundle_present=True,
                bootstrap_ready=True,
                prepare_temporary_ollama=True,
            )
            planning = plan_installation(report, root, options)
            self.assertTrue(planning.is_executable)
            from setup_cli.wizard_orchestrator import _configuration_request

            preview = configuration_manager.preview(_configuration_request(planning))
            self.assertFalse(preview.blocked)
            fake_client = FakeOllama(
                (
                    OllamaResponse("unavailable"),
                    OllamaResponse(
                        "present", ("llama3:latest", "nomic-embed-text:latest")
                    ),
                    OllamaResponse(
                        "present", ("llama3:latest", "nomic-embed-text:latest")
                    ),
                    OllamaResponse("present", ("nomic-embed-text:latest",)),
                    OllamaResponse(
                        "present", ("llama3:latest", "nomic-embed-text:latest")
                    ),
                    OllamaResponse("present", ("nomic-embed-text:latest",)),
                    OllamaResponse(
                        "present", ("llama3:latest", "nomic-embed-text:latest")
                    ),
                )
            )
            checks_pass = [
                CheckResult(
                    check.check_id,
                    check.category,
                    Status.PASS,
                    "synthetic final probe",
                    required=check.required,
                    detected_version=check.detected_version,
                    model_name=check.model_name,
                )
                for check in checks
            ]
            process_factory = unittest.mock.Mock(return_value=FakeProcess())
            production_adapter = None

            class CompositeAdapter:
                name = "test-composite"

                def supports(self, _platform):
                    return True

                def validate_execution_binding(self, result, current_context, auth):
                    return production_adapter.validate_execution_binding(
                        result, current_context, auth
                    )

                def supports_action(self, _action):
                    if _action.action_id in {
                        "ollama.reuse",
                        "ollama.verify",
                        "ollama.install",
                        "ollama.service.verify",
                        "ollama.service.start_temp",
                        "ollama.service.stop_temp",
                        "model.chat.verify",
                        "model.embedding.verify",
                        "model.chat.download",
                        "model.embedding.download",
                        "model.chat.final_verify",
                        "model.embedding.final_verify",
                        "embedding.dimension.verify",
                        "installation.verify",
                        "config.reuse",
                        "config.configure.backup",
                        "config.configure",
                        "config.configure.verify",
                        "config.models.backup",
                        "config.models.configure",
                        "config.models.verify",
                        "config.verify",
                    }:
                        return production_adapter.supports_action(_action)
                    return True

                def execute(self, action, current_context, **kwargs):
                    if action.action_id in {
                        "ollama.reuse",
                        "ollama.verify",
                        "ollama.install",
                        "ollama.service.verify",
                        "ollama.service.start_temp",
                        "ollama.service.stop_temp",
                        "model.chat.verify",
                        "model.embedding.verify",
                        "model.chat.download",
                        "model.embedding.download",
                        "model.chat.final_verify",
                        "model.embedding.final_verify",
                        "embedding.dimension.verify",
                        "installation.verify",
                        "config.reuse",
                        "config.configure.backup",
                        "config.configure",
                        "config.configure.verify",
                        "config.models.backup",
                        "config.models.configure",
                        "config.models.verify",
                        "config.verify",
                    }:
                        return production_adapter.execute(
                            action, current_context, **kwargs
                        )
                    return ActionResult(
                        action.action_id,
                        ActionStatus.SUCCESS,
                        "test.synthetic_success",
                        satisfied_check_ids=action.check_ids,
                        satisfied_verification_ids=(
                            action.verification_ids
                            if action.action_id in {"widget.build", "widget.verify"}
                            else ()
                        ),
                        bootstrap_ready=(
                            True if action.action_id == "bootstrap.verify" else None
                        ),
                    )

            required_individual = frozenset(
                action.action_id
                for action in planning.plan.actions
                if action.confirmation_type == ConfirmationType.INDIVIDUAL
            )
            authorization = ExecutionAuthorization(
                planning_fingerprint(planning, context),
                True,
                required_individual,
                frozenset(
                    (action.action_id, preview.snapshot_id)
                    for action in planning.plan.actions
                    if action.action_id
                    in {
                        "config.reuse",
                        "config.configure.backup",
                        "config.configure",
                        "config.configure.verify",
                        "config.models.backup",
                        "config.models.configure",
                        "config.models.verify",
                        "config.verify",
                    }
                ),
            )
            production_adapter = MacOSInstallerAdapter(
                runner=brew_runner,
                configuration_manager=configuration_manager,
                configuration_preview=preview,
                planning_result=planning,
                authorization=authorization,
                ollama_client=fake_client,
                process_factory=process_factory,
                diagnostics=lambda _context: (platform, checks_pass),
            )
            with (
                patch(
                    "setup_cli.installation.executor.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "setup_cli.installation.executor.platform.machine",
                    return_value="arm64",
                ),
                patch(
                    "setup_cli.installation.macos._find_executable",
                    return_value=None,
                ),
                patch(
                    "setup_cli.installation.macos._formula_prefix_valid",
                    return_value=True,
                ),
                patch(
                    "setup_cli.installation.command._terminate_process_group",
                    return_value=True,
                ) as terminate,
                patch.object(
                    production_adapter, "_process_owns_endpoint", return_value=True
                ),
            ):
                result = execute_installation(
                    planning,
                    context,
                    CompositeAdapter(),
                    authorization,
                )
            terminate.assert_called_once()
            self.assertEqual(result.status.value, "success")
            self.assertTrue(result.installation_ready)
            self.assertIn((brew, ("install", "ollama")), brew_runner.calls)
            self.assertEqual(fake_client.pull_calls, [(ENDPOINT, "llama3")])
            self.assertEqual(
                process_factory.call_args.args[0],
                [str(prefix / "bin" / "ollama"), "serve"],
            )
            self.assertEqual(
                sum(
                    action_id == "ollama.service.stop_temp"
                    for action_id in [item.action_id for item in result.action_results]
                ),
                1,
            )

            appeared_client = FakeOllama(
                (
                    OllamaResponse("unavailable"),
                    OllamaResponse(
                        "present", ("llama3:latest", "nomic-embed-text:latest")
                    ),
                    OllamaResponse(
                        "present", ("llama3:latest", "nomic-embed-text:latest")
                    ),
                    OllamaResponse("present", ("nomic-embed-text:latest",)),
                    OllamaResponse("present", ("nomic-embed-text:latest",)),
                    OllamaResponse(
                        "present", ("llama3:latest", "nomic-embed-text:latest")
                    ),
                    OllamaResponse(
                        "present", ("llama3:latest", "nomic-embed-text:latest")
                    ),
                    OllamaResponse(
                        "present", ("llama3:latest", "nomic-embed-text:latest")
                    ),
                )
            )
            appeared_process = FakeProcess()
            production_adapter = MacOSInstallerAdapter(
                runner=brew_runner,
                configuration_manager=configuration_manager,
                configuration_preview=preview,
                planning_result=planning,
                authorization=authorization,
                ollama_client=appeared_client,
                process_factory=unittest.mock.Mock(return_value=appeared_process),
                diagnostics=lambda _context: (platform, checks_pass),
            )
            with (
                patch(
                    "setup_cli.installation.executor.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "setup_cli.installation.executor.platform.machine",
                    return_value="arm64",
                ),
                patch(
                    "setup_cli.installation.macos._find_executable",
                    return_value=None,
                ),
                patch(
                    "setup_cli.installation.macos._formula_prefix_valid",
                    return_value=True,
                ),
                patch(
                    "setup_cli.installation.command._terminate_process_group",
                    return_value=True,
                ),
                patch.object(
                    production_adapter, "_process_owns_endpoint", return_value=True
                ),
            ):
                appeared_run = execute_installation(
                    planning, context, CompositeAdapter(), authorization
                )
            self.assertEqual(appeared_run.status.value, "success")
            self.assertEqual(appeared_client.pull_calls, [])
            self.assertEqual(
                next(
                    item
                    for item in appeared_run.action_results
                    if item.action_id == "model.chat.download"
                ).status,
                ActionStatus.SKIPPED,
            )

            failed_process = FakeProcess()
            failed_client = FakeOllama(
                (
                    OllamaResponse("unavailable"),
                    OllamaResponse("present"),
                    OllamaResponse("present"),
                    OllamaResponse("present", ()),
                    OllamaResponse("present", ()),
                    OllamaResponse("present", ()),
                ),
                pull_result="failed",
            )
            production_adapter = MacOSInstallerAdapter(
                runner=brew_runner,
                configuration_manager=configuration_manager,
                configuration_preview=preview,
                planning_result=planning,
                authorization=authorization,
                ollama_client=failed_client,
                process_factory=unittest.mock.Mock(return_value=failed_process),
                diagnostics=lambda _context: (platform, checks_pass),
            )
            with (
                patch(
                    "setup_cli.installation.executor.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "setup_cli.installation.executor.platform.machine",
                    return_value="arm64",
                ),
                patch(
                    "setup_cli.installation.macos._find_executable",
                    return_value=None,
                ),
                patch(
                    "setup_cli.installation.macos._formula_prefix_valid",
                    return_value=True,
                ),
                patch(
                    "setup_cli.installation.command._terminate_process_group",
                    return_value=True,
                ) as failed_cleanup,
                patch.object(
                    production_adapter, "_process_owns_endpoint", return_value=True
                ),
            ):
                failed_run = execute_installation(
                    planning, context, CompositeAdapter(), authorization
                )
            failed_cleanup.assert_called_once_with(failed_process, failed_process.pid)
            self.assertEqual(failed_run.status.value, "failed")
            self.assertEqual(
                next(
                    item
                    for item in failed_run.action_results
                    if item.action_id == "model.chat.download"
                ).status,
                ActionStatus.FAILED,
            )
            self.assertEqual(
                next(
                    item
                    for item in failed_run.action_results
                    if item.action_id == "ollama.service.stop_temp"
                ).status,
                ActionStatus.SUCCESS,
            )

            # On a fresh plan with an already installed tool, a racing service
            # that answers after our child exits must fail and still clean the
            # child registered by this Executor run.
            healthy_tool_checks = [
                replace(check, status=Status.PASS)
                if check.check_id == "ollama.installed"
                else check
                for check in checks
            ]
            planning2 = plan_installation(
                DoctorReport(platform, healthy_tool_checks), root, options
            )
            context2 = ExecutionContext(
                root,
                ollama_path=prefix / "bin" / "ollama",
                path_entries=(brew_bin,),
            )
            raced_process = FakeProcess()
            configuration_manager2 = ConfigurationManager(context2, environ=environment)
            preview2 = configuration_manager2.preview(_configuration_request(planning2))

            class RaceClient(FakeOllama):
                def tags(self, endpoint):
                    response = super().tags(endpoint)
                    if response.state == "present":
                        raced_process.returncode = 0
                    return response

            production_adapter = MacOSInstallerAdapter(
                runner=brew_runner,
                configuration_manager=configuration_manager2,
                configuration_preview=preview2,
                planning_result=planning2,
                ollama_client=RaceClient(
                    (OllamaResponse("unavailable"), OllamaResponse("present"))
                ),
                process_factory=unittest.mock.Mock(return_value=raced_process),
                diagnostics=lambda _context: (platform, checks_pass),
            )
            authorization2 = ExecutionAuthorization(
                planning_fingerprint(planning2, context2),
                True,
                frozenset(
                    action.action_id
                    for action in planning2.plan.actions
                    if action.confirmation_type == ConfirmationType.INDIVIDUAL
                ),
                frozenset(
                    (action.action_id, preview2.snapshot_id)
                    for action in planning2.plan.actions
                    if action.action_id
                    in {
                        "config.reuse",
                        "config.configure.backup",
                        "config.configure",
                        "config.configure.verify",
                        "config.models.backup",
                        "config.models.configure",
                        "config.models.verify",
                        "config.verify",
                    }
                ),
            )
            production_adapter._authorization = authorization2
            with (
                patch(
                    "setup_cli.installation.executor.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "setup_cli.installation.executor.platform.machine",
                    return_value="arm64",
                ),
                patch(
                    "setup_cli.installation.macos._find_executable",
                    return_value=None,
                ),
                patch(
                    "setup_cli.installation.command._terminate_process_group",
                    return_value=True,
                ) as race_cleanup,
            ):
                raced_result = execute_installation(
                    planning2,
                    context2,
                    CompositeAdapter(),
                    authorization2,
                )
            race_cleanup.assert_called_once_with(raced_process, raced_process.pid)
            self.assertEqual(raced_result.status.value, "failed")
            self.assertEqual(
                next(
                    item
                    for item in raced_result.action_results
                    if item.action_id == "ollama.service.start_temp"
                ).error_code,
                "installer.ollama_start_failed",
            )
            self.assertEqual(
                next(
                    item
                    for item in raced_result.action_results
                    if item.action_id == "ollama.service.stop_temp"
                ).status,
                ActionStatus.SUCCESS,
            )

    @unittest.skipUnless(
        os.name == "posix" and hasattr(os, "fchmod") and hasattr(os, "O_NOFOLLOW"),
        "full configure-to-final-gate flow requires POSIX fchmod/O_NOFOLLOW for "
        "private configuration writes",
    )
    def test_real_planner_executor_adapter_and_manager_configure_to_final_gate(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"
            (root / "apps" / "api").mkdir(parents=True)
            artifact = root / "apps" / "widget" / "dist" / "widget.js"
            artifact.parent.mkdir(parents=True)
            artifact.write_bytes(b"verified widget artifact")
            repository = Path(__file__).resolve().parents[3]
            for relative in ("package.json", ".nvmrc", "apps/api/pyproject.toml"):
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(repository / relative, target)

            ollama = self._write_tool(
                Path(temporary)
                / "bin"
                / ("ollama.exe" if os.name == "nt" else "ollama"),
                'echo "ollama version 0.5.0"',
            )
            context = ExecutionContext(root, ollama_path=ollama)
            manager = ConfigurationManager(context, environ={})
            facts = manager.inspect().facts
            platform_info = {
                "operating_system": "Darwin",
                "architecture": "arm64",
                "supported": True,
            }
            checks = [
                CheckResult(
                    check_id,
                    "test",
                    Status.FAIL
                    if check_id in {"config.env", "config.required", "config.provider"}
                    else Status.PASS,
                    "synthetic final probe",
                    required=check_id
                    not in {"tool.homebrew", "service.api", "service.frontend"},
                    detected_version={
                        "tool.node": "20.0.0",
                        "tool.pnpm": "10.33.0",
                        "tool.python": "3.13.0",
                    }.get(check_id),
                    model_name=(
                        "qwen3.5:4b"
                        if check_id == "ollama.chat_model"
                        else "nomic-embed-text"
                        if check_id == "ollama.embedding_model"
                        else None
                    ),
                )
                for check_id in CHECK_IDS
            ]
            planning = plan_installation(
                DoctorReport(platform_info, checks),
                root,
                PlannerOptions(
                    configuration=facts,
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            self.assertTrue(planning.is_executable, planning.issues)
            final_checks = [
                replace(check, status=Status.PASS)
                if check.check_id
                in {"config.env", "config.required", "config.provider"}
                else check
                for check in checks
            ]
            preview = manager.preview()
            self.assertFalse(preview.blocked, preview.error_code)
            config_action_ids = {
                action.action_id
                for action in planning.plan.actions
                if action.action_id.startswith("config.")
            }
            authorization = ExecutionAuthorization(
                planning_fingerprint(planning, context),
                True,
                frozenset(
                    action.action_id
                    for action in planning.plan.actions
                    if action.confirmation_type == ConfirmationType.INDIVIDUAL
                ),
                frozenset(
                    (action_id, preview.snapshot_id) for action_id in config_action_ids
                ),
            )
            class DefaultModelOllama(FakeOllama):
                def tags(self, _endpoint):
                    return OllamaResponse("present", ("qwen3.5:4b", "nomic-embed-text:latest"))

            production = MacOSInstallerAdapter(
                configuration_manager=manager,
                configuration_preview=preview,
                planning_result=planning,
                authorization=authorization,
                ollama_client=DefaultModelOllama(),
                diagnostics=lambda _context: (platform_info, final_checks),
            )
            production_action_ids = {
                "ollama.reuse",
                "ollama.verify",
                "ollama.install",
                "ollama.service.verify",
                "ollama.service.start_temp",
                "ollama.service.stop_temp",
                "model.chat.verify",
                "model.embedding.verify",
                "model.chat.download",
                "model.embedding.download",
                "model.chat.final_verify",
                "model.embedding.final_verify",
                "embedding.dimension.verify",
                "installation.verify",
                "widget.build",
                "widget.verify",
            }

            class ConfigIntegrationAdapter:
                name = "test-config-production-composite"

                def supports(self, _platform):
                    return True

                def validate_execution_binding(self, plan, current_context, auth):
                    return production.validate_execution_binding(
                        plan, current_context, auth
                    )

                def supports_action(self, action):
                    if action.action_id in config_action_ids | production_action_ids:
                        return production.supports_action(action)
                    return True

                def execute(self, action, current_context, **kwargs):
                    if action.action_id in config_action_ids | production_action_ids:
                        return production.execute(action, current_context, **kwargs)
                    return ActionResult(
                        action.action_id,
                        ActionStatus.SUCCESS,
                        "test.synthetic_success",
                        satisfied_check_ids=action.check_ids,
                        bootstrap_ready=(
                            True if action.action_id == "bootstrap.verify" else None
                        ),
                    )

            with (
                patch(
                    "setup_cli.installation.executor.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "setup_cli.installation.executor.platform.machine",
                    return_value="arm64",
                ),
            ):
                result = execute_installation(
                    planning, context, ConfigIntegrationAdapter(), authorization
                )
            self.assertEqual(
                result.status.value,
                "success",
                (
                    result.known_limitations,
                    [
                        (item.action_id, item.status, item.error_code)
                        for item in result.action_results
                    ],
                ),
            )
            self.assertTrue(result.installation_ready)
            self.assertTrue(manager.config_path.is_file())
            self.assertIn(
                "config.configure",
                [action.action_id for action in result.action_results],
            )
            self.assertEqual(manager.inspect().facts.embedding_dimension, 768)


if __name__ == "__main__":
    unittest.main()
