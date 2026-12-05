import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from rich.console import Console
from setup_cli.core.commands import _child_environment, run_command
from setup_cli.core.http import (
    NoRedirectHandler,
    open_without_redirect,
    validate_loopback_http_url,
)
from setup_cli.core.models import CheckResult, DoctorReport, Status
from setup_cli.core.versions import at_least, parse_version
from setup_cli.deployments.local import (
    LocalDeployment,
    _api_dependencies,
    _config_check,
    _frontend_dependencies,
    _service,
    _tool,
    read_env,
)
from setup_cli.doctor import main
from setup_cli.platforms import darwin, get_platform_adapter
from setup_cli.platforms.darwin import DarwinPlatformAdapter
from setup_cli.platforms.unsupported import UnsupportedPlatformAdapter
from setup_cli.providers.ollama import (
    canonical_model_name,
    check_model,
    check_service,
    fetch_models,
)
from setup_cli.ui.json_output import render_json
from setup_cli.ui.terminal import render_terminal


class VersionTests(unittest.TestCase):
    def test_version_parse_and_compatibility(self):
        self.assertEqual(parse_version("v22.3.1"), (22, 3, 1))
        self.assertIsNone(parse_version("unknown"))
        self.assertTrue(at_least("22.1", "20"))
        self.assertFalse(at_least("18.9", "20"))
        self.assertFalse(at_least("20.0.0-rc.1", "20"))
        self.assertIsNone(at_least("unknown", "20"))

    def test_tool_versions_and_requirements_keep_consistent_formats(self):
        from setup_cli.core.commands import CommandResult

        with patch(
            "setup_cli.deployments.local.run_command",
            return_value=CommandResult("node", 0, "v22.2.0"),
        ):
            self.assertEqual(
                _tool("tool.node", ["node", "--version"], True, "20").required_version,
                ">=20",
            )
        with patch(
            "setup_cli.deployments.local.run_command",
            return_value=CommandResult("pnpm", None, error="not_found"),
        ):
            self.assertEqual(
                _tool(
                    "tool.pnpm", ["pnpm", "--version"], True, "10.33.0", True
                ).required_version,
                "==10.33.0",
            )


class PlatformTests(unittest.TestCase):
    @patch.object(darwin.platform, "system", return_value="Windows")
    @patch.object(darwin.platform, "machine", return_value="AMD64")
    def test_unsupported_platform_is_boolean_and_required_unverified(self, *_):
        info, check = darwin.identify()
        self.assertIs(info["supported"], False)
        self.assertTrue(check.required)
        self.assertEqual(DoctorReport(info, [check]).exit_code, 3)

    @patch.object(darwin.platform, "system", return_value="Darwin")
    @patch.object(darwin.platform, "machine", return_value="arm64")
    def test_apple_silicon_is_supported(self, *_):
        self.assertIs(darwin.identify()[0]["supported"], True)

    @patch.object(darwin.platform, "system", return_value="Darwin")
    @patch.object(darwin.platform, "machine", return_value="arm64")
    def test_darwin_adapter_reports_supported_apple_silicon(self, *_):
        info, check = DarwinPlatformAdapter().identify()
        self.assertIs(info["supported"], True)
        self.assertEqual(check.check_id, "platform.support")
        self.assertEqual(check.status, Status.PASS)

    def test_platform_selection_uses_explicit_unsupported_adapter(self):
        adapter = get_platform_adapter("Windows")
        self.assertIsInstance(adapter, UnsupportedPlatformAdapter)
        with patch(
            "setup_cli.platforms.unsupported.platform.system",
            return_value="Windows",
        ):
            info, check = adapter.identify()
        self.assertEqual(info["operating_system"], "Windows")
        self.assertIs(info["supported"], False)
        self.assertEqual(check.status, Status.WARNING)
        self.assertEqual(DoctorReport(info, [check]).exit_code, 3)

    def test_platform_selection_uses_darwin_adapter(self):
        self.assertIsInstance(get_platform_adapter("Darwin"), DarwinPlatformAdapter)


class CommandTests(unittest.TestCase):
    def test_missing_command(self):
        with patch("setup_cli.core.commands.shutil.which", return_value=None):
            self.assertEqual(run_command(["missing"]).error, "not_found")

    def test_command_executes_without_shell_and_captures_output(self):
        result = run_command([sys.executable, "-c", "print('safe')"])
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "safe")

    def test_command_nonzero_exit_is_preserved(self):
        result = run_command([sys.executable, "-c", "raise SystemExit(7)"])
        self.assertEqual(result.returncode, 7)

    def test_timeout_is_reported(self):
        result = run_command(
            [sys.executable, "-c", "import time; time.sleep(2)"], timeout=0.05
        )
        self.assertTrue(result.timed_out)

    def test_child_environment_filters_secrets_and_disables_corepack_network(self):
        with patch.dict(
            os.environ,
            {"PATH": "/bin", "OPENAI_API_KEY": "secret", "PYTHONPATH": "/evil"},
            clear=True,
        ):
            env = _child_environment()
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotIn("PYTHONPATH", env)
        self.assertEqual(env["COREPACK_ENABLE_NETWORK"], "0")

    def test_output_capture_is_bounded(self):
        result = run_command([sys.executable, "-c", "print('x'*10000)"])
        self.assertLessEqual(len(result.stdout.encode()), 1000)

    def test_tool_absence_and_version_mismatch(self):
        from setup_cli.core.commands import CommandResult

        with patch(
            "setup_cli.deployments.local.run_command",
            return_value=CommandResult("brew", None, error="not_found"),
        ):
            self.assertEqual(
                _tool("tool.homebrew", ["brew", "--version"], False).status,
                Status.WARNING,
            )
        with patch(
            "setup_cli.deployments.local.run_command",
            return_value=CommandResult("node", 0, "v18.0.0"),
        ):
            check = _tool("tool.node", ["node", "--version"], True, "20")
            self.assertEqual(check.status, Status.FAIL)
            self.assertEqual(check.required_version, ">=20")
        with patch(
            "setup_cli.deployments.local.run_command",
            return_value=CommandResult("pnpm", 0, "10.32.0"),
        ):
            check = _tool("tool.pnpm", ["pnpm", "--version"], True, "10.33.0", True)
            self.assertEqual(check.status, Status.FAIL)
            self.assertEqual(check.required_version, "==10.33.0")
        with patch(
            "setup_cli.deployments.local.run_command",
            return_value=CommandResult("node", 0, ""),
        ):
            self.assertEqual(
                _tool("tool.node", ["node", "--version"], True, "20").status,
                Status.WARNING,
            )


class ConfigurationTests(unittest.TestCase):
    @staticmethod
    def add_api_settings(path: Path) -> None:
        settings = path.parent / "src/config.py"
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(
            "class Settings:\n"
            "    jwt_secret: str = 'test-default'\n"
            "    default_chat_provider: str = 'anthropic'\n"
            "    default_chat_model: str = 'chat-default'\n"
            "    default_embedding_provider: str = 'openai'\n"
            "    default_embedding_model: str = 'embedding-default'\n"
            "    ollama_base_url: str = 'http://localhost:11434'\n",
            encoding="utf-8",
        )

    def test_dotenv_export_quotes_interpolation_comments_and_control_characters(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            self.add_api_settings(path)
            path.write_text(
                (
                    'export EMPTY\nexport BASE="hello world"\nVALUE="${BASE}!"\n'
                    "BRACED=${BASE}\n"
                    "FALLBACK=${UNSET:-fallback}\nEMPTY_VALUE=\n"
                    "EMPTY_FALLBACK=${EMPTY_VALUE:-fallback}\n"
                    "UNQUOTED=$BASE # comment\nCTRL=ok\x1b[31m\n"
                ),
                encoding="utf-8",
            )
            values = read_env(path, {})
        self.assertEqual(values["VALUE"], "hello world!")
        self.assertEqual(values["BRACED"], "hello world")
        self.assertNotIn("EMPTY", values)
        self.assertEqual(values["FALLBACK"], "fallback")
        self.assertEqual(values["EMPTY_FALLBACK"], "")
        self.assertEqual(values["UNQUOTED"], "$BASE")
        self.assertNotIn("\x1b", values["CTRL"])

    def test_environment_overrides_dotenv_case_insensitively(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            self.add_api_settings(path)
            path.write_text("DEFAULT_CHAT_PROVIDER=ollama\n", encoding="utf-8")
            values = read_env(path, {"default_chat_provider": "openai"})
        self.assertEqual(values["DEFAULT_CHAT_PROVIDER"], "openai")

    def test_env_missing_is_warning_and_api_defaults_apply(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            self.add_api_settings(path)
            status, checks, values = _config_check(path, {})
            self.assertFalse(path.exists())
        self.assertEqual(status.status, Status.WARNING)
        self.assertEqual(checks[0].status, Status.PASS)
        self.assertEqual(values["DEFAULT_CHAT_PROVIDER"], "anthropic")

    def test_required_empty_fields_and_provider_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            self.add_api_settings(path)
            path.write_text(
                "DEFAULT_CHAT_MODEL=\nDEFAULT_EMBEDDING_MODEL=\nDEFAULT_CHAT_PROVIDER=ollama\nDEFAULT_EMBEDDING_PROVIDER=ollama\n",
                encoding="utf-8",
            )
            _, checks, _ = _config_check(path, {})
        self.assertEqual(checks[0].status, Status.FAIL)
        self.assertEqual(checks[1].status, Status.PASS)

    def test_empty_model_interpolation_fails_even_when_fallback_model_exists(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            self.add_api_settings(path)
            path.write_text(
                "FALLBACK_MODEL=\n"
                "DEFAULT_CHAT_PROVIDER=ollama\n"
                "DEFAULT_EMBEDDING_PROVIDER=ollama\n"
                "DEFAULT_CHAT_MODEL=${FALLBACK_MODEL:-llama3}\n"
                "DEFAULT_EMBEDDING_MODEL=nomic-embed-text\n",
                encoding="utf-8",
            )
            env_check, config_checks, values = _config_check(path, {})

        self.assertEqual(values["DEFAULT_CHAT_MODEL"], "")
        self.assertEqual(config_checks[0].status, Status.FAIL)
        self.assertEqual(config_checks[1].status, Status.PASS)
        fallback_model = check_model(
            "llama3", ["llama3:latest"], "ollama.chat_model", "provider"
        )
        self.assertEqual(fallback_model.status, Status.PASS)
        skipped_configured_model = CheckResult(
            "ollama.chat_model",
            "provider",
            Status.SKIPPED,
            "No configured chat model to check.",
        )
        report = DoctorReport(
            {"supported": True}, [env_check, *config_checks, skipped_configured_model]
        )
        self.assertEqual(report.exit_code, 1)

    def test_secrets_never_appear_in_check_results(self):
        secret = "SYNTHETIC_SECRET_001"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text(f"JWT_SECRET={secret}\n", encoding="utf-8")
            original = path.read_bytes()
            env_check, checks, _ = _config_check(path, {})
            rendered = render_json(DoctorReport({}, [env_check, *checks]))
            self.assertNotIn(secret, rendered)
            self.assertEqual(path.read_bytes(), original)

    def test_unreadable_env_is_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.touch()
            with patch.object(Path, "read_text", side_effect=PermissionError):
                check, config, values = _config_check(path)
        self.assertEqual(check.status, Status.ERROR)
        self.assertFalse(config)
        self.assertFalse(values)


class HttpTests(unittest.TestCase):
    def test_only_http_loopback_urls_are_accepted(self):
        self.assertEqual(
            validate_loopback_http_url("http://localhost:11434/"),
            ("http://127.0.0.1:11434", None),
        )
        self.assertEqual(
            validate_loopback_http_url("https://[::1]:11434/"),
            ("https://[::1]:11434", None),
        )
        for url in (
            "file:///etc/passwd",
            "ftp://127.0.0.1",
            "http://example.com",
            "http://user:pass@localhost",
            "http://localhost/path\nX: y",
        ):
            with self.subTest(url=url):
                self.assertIsNotNone(validate_loopback_http_url(url)[1])

    def test_proxy_is_disabled_and_redirect_handler_rejects_redirects(self):
        with patch("setup_cli.core.http.urllib.request.build_opener") as build:
            opener = MagicMock()
            build.return_value = opener
            request = MagicMock()
            open_without_redirect(request, 1.0)
            handlers = build.call_args.args
            self.assertEqual(handlers[0].proxies, {})
            self.assertIs(handlers[1], NoRedirectHandler)
        handler = NoRedirectHandler()
        self.assertIsNone(
            handler.redirect_request(None, None, 302, "Found", {}, "http://127.0.0.1/")
        )

    @patch("setup_cli.providers.ollama.open_without_redirect")
    def test_ollama_models_response_and_unreachable_service(self, open_request):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = (
            b'{"models":[{"name":"llama3:latest"}]}'
        )
        open_request.return_value = response
        self.assertEqual(
            fetch_models("http://localhost:11434"), (["llama3:latest"], None)
        )
        self.assertEqual(
            open_request.call_args.args[0].full_url,
            "http://127.0.0.1:11434/api/tags",
        )
        self.assertEqual(open_request.call_args.kwargs["timeout"], 3.0)
        self.assertEqual(check_service("http://localhost:11434")[0].status, Status.PASS)
        open_request.side_effect = TimeoutError()
        self.assertEqual(fetch_models("http://localhost:11434"), (None, "unreachable"))

    def test_stopped_optional_api_and_dashboard_are_warnings(self):
        with patch(
            "setup_cli.deployments.local.open_without_redirect",
            side_effect=OSError("offline"),
        ):
            api = _service("service.api", "http://127.0.0.1:8000/health", False)
            dashboard = _service("service.frontend", "http://127.0.0.1:3000/", False)
        self.assertEqual(api.status, Status.WARNING)
        self.assertEqual(dashboard.status, Status.WARNING)
        self.assertEqual(DoctorReport({}, [api, dashboard]).exit_code, 0)


class OllamaModelTests(unittest.TestCase):
    def test_model_tag_and_namespace_matching(self):
        self.assertEqual(canonical_model_name("llama3"), "llama3:latest")
        self.assertEqual(
            canonical_model_name("registry.example/team/model"),
            "registry.example/team/model:latest",
        )
        self.assertEqual(
            check_model(
                "llama3", ["llama3:latest"], "ollama.chat_model", "provider"
            ).status,
            Status.PASS,
        )
        self.assertEqual(
            check_model(
                "llama3", ["llama3:8b"], "ollama.chat_model", "provider"
            ).status,
            Status.FAIL,
        )
        self.assertEqual(
            check_model(
                "llama3:8b", ["llama3:latest"], "ollama.chat_model", "provider"
            ).status,
            Status.FAIL,
        )
        self.assertEqual(
            check_model(
                "team/model:Q4", ["team/model:Q4"], "ollama.chat_model", "provider"
            ).status,
            Status.PASS,
        )


class DependencyTests(unittest.TestCase):
    def test_local_deployment_accepts_provider_injection(self):
        provider = object()
        self.assertIs(LocalDeployment(provider).provider, provider)

    def test_local_deployment_uses_injected_platform_adapter(self):
        platform_check = CheckResult(
            "platform.support", "platform", Status.PASS, "Injected platform"
        )
        platform_adapter = MagicMock()
        platform_adapter.identify.return_value = (
            {"operating_system": "SyntheticOS", "supported": True},
            platform_check,
        )
        provider = MagicMock()
        ordinary_check = CheckResult("ok", "test", Status.PASS, "ok")
        config_status = CheckResult(
            "config.env", "configuration", Status.WARNING, "missing", required=False
        )
        config_checks = [
            CheckResult("config.required", "configuration", Status.PASS, "ok"),
            CheckResult("config.provider", "configuration", Status.WARNING, "outside"),
        ]

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "package.json").write_text(
                '{"packageManager":"pnpm@10.33.0","engines":{"node":">=20"}}',
                encoding="utf-8",
            )
            (root / "apps/api").mkdir(parents=True)
            (root / "apps/api/pyproject.toml").write_text(
                '[project]\nrequires-python = ">=3.13"\n', encoding="utf-8"
            )
            with (
                patch("setup_cli.deployments.local._tool", return_value=ordinary_check),
                patch(
                    "setup_cli.deployments.local._frontend_dependencies",
                    return_value=ordinary_check,
                ),
                patch(
                    "setup_cli.deployments.local._api_dependencies",
                    return_value=ordinary_check,
                ),
                patch(
                    "setup_cli.deployments.local._config_check",
                    return_value=(config_status, config_checks, {}),
                ),
                patch(
                    "setup_cli.deployments.local._service",
                    return_value=ordinary_check,
                ),
                patch(
                    "setup_cli.platforms.darwin.identify",
                    side_effect=AssertionError("Darwin implementation was called"),
                ),
            ):
                info, checks = LocalDeployment(provider, platform_adapter).diagnose(root)

        platform_adapter.identify.assert_called_once_with()
        self.assertEqual(info["operating_system"], "SyntheticOS")
        self.assertIn(platform_check, checks)

    def test_local_deployment_selects_default_platform_adapter(self):
        with patch(
            "setup_cli.deployments.local.get_platform_adapter",
            return_value=object(),
        ) as select_adapter:
            deployment = LocalDeployment()
        select_adapter.assert_called_once_with()
        self.assertIs(deployment.platform_adapter, select_adapter.return_value)

    def test_frontend_dependency_probe_states(self):
        from setup_cli.core.commands import CommandResult

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch(
                "setup_cli.deployments.local.run_command",
                return_value=CommandResult("node", 0),
            ):
                self.assertEqual(_frontend_dependencies(root).status, Status.PASS)
            with patch(
                "setup_cli.deployments.local.run_command",
                return_value=CommandResult("node", 1),
            ):
                self.assertEqual(_frontend_dependencies(root).status, Status.FAIL)
            with patch(
                "setup_cli.deployments.local.run_command",
                return_value=CommandResult(
                    "node", None, error="timeout", timed_out=True
                ),
            ):
                self.assertEqual(_frontend_dependencies(root).status, Status.ERROR)

    def test_api_dependency_probe_requires_existing_venv(self):
        from setup_cli.core.commands import CommandResult

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(_api_dependencies(root).status, Status.FAIL)
            python = root / "apps/api/.venv/bin/python"
            python.parent.mkdir(parents=True)
            python.touch()
            (root / "apps/api/.venv/lib/python3.13/site-packages").mkdir(parents=True)
            with patch(
                "setup_cli.deployments.local.run_command",
                return_value=CommandResult(str(python), 0),
            ) as command:
                self.assertEqual(_api_dependencies(root).status, Status.PASS)
                self.assertIn("-B", command.call_args.args[0])
            with patch(
                "setup_cli.deployments.local.run_command",
                return_value=CommandResult(
                    str(python), None, error="timeout", timed_out=True
                ),
            ):
                self.assertEqual(_api_dependencies(root).status, Status.ERROR)


class OutputAndExitTests(unittest.TestCase):
    def test_exit_code_priority_and_optional_states(self):
        def report(*checks):
            return DoctorReport({}, list(checks)).exit_code

        passed = CheckResult("a", "tool", Status.PASS, "ok", required=True)
        self.assertEqual(report(passed), 0)
        self.assertEqual(
            report(CheckResult("a", "tool", Status.FAIL, "missing", required=True)), 1
        )
        self.assertEqual(
            report(
                CheckResult("a", "tool", Status.ERROR, "error"),
                CheckResult("b", "tool", Status.FAIL, "missing", required=True),
            ),
            2,
        )
        self.assertEqual(
            report(
                CheckResult("a", "tool", Status.FAIL, "missing", required=True),
                CheckResult(
                    "b", "provider", Status.SKIPPED, "unverified", required=True
                ),
            ),
            1,
        )
        self.assertEqual(
            report(
                CheckResult(
                    "a", "provider", Status.SKIPPED, "unverified", required=True
                )
            ),
            3,
        )
        self.assertEqual(
            report(check_model("llama3", [], "ollama.chat_model", "provider")),
            1,
        )
        self.assertEqual(
            report(CheckResult("a", "service", Status.WARNING, "offline")), 0
        )
        self.assertEqual(
            report(
                CheckResult("a", "tool", Status.WARNING, "unverified", required=True)
            ),
            3,
        )

    def test_json_platform_type_model_name_and_null_strategy(self):
        report = DoctorReport(
            {"supported": False},
            [
                CheckResult(
                    "model", "provider", Status.PASS, "ok", model_name="llama3:latest"
                )
            ],
        )
        payload = json.loads(render_json(report))
        self.assertIs(payload["platform"]["supported"], False)
        self.assertEqual(payload["exit_code"], 0)
        self.assertEqual(payload["checks"][0]["model_name"], "llama3:latest")
        self.assertIsNone(payload["checks"][0]["detected_version"])
        self.assertIsNone(payload["checks"][0]["required_version"])
        private = render_json(
            DoctorReport(
                {},
                [
                    CheckResult(
                        "x",
                        "x",
                        Status.WARNING,
                        "/Users/synthetic-user/Library/private.env",
                    )
                ],
            )
        )
        self.assertNotIn("synthetic-user", private)

    def test_model_name_absolute_paths_are_redacted_but_registry_names_are_kept(self):
        model_names = [
            "/opt/local/synthetic-user/models/private",
            r"C:\Users\synthetic-user\models\private",
            "registry.example:5000/team/model:Q4",
            "namespace/model:latest",
        ]
        report = DoctorReport(
            {},
            [
                CheckResult("model", "provider", Status.PASS, "model", model_name=name)
                for name in model_names
            ],
        )
        payload = json.loads(render_json(report))
        displayed_names = [check["model_name"] for check in payload["checks"]]
        self.assertEqual(displayed_names[:2], ["[local path omitted]"] * 2)
        self.assertEqual(displayed_names[2:], model_names[2:])

    def test_localized_keys_are_complete_for_supported_messages(self):
        from setup_cli.locales import CATALOG, localize_check

        for key, pair in CATALOG.items():
            result = localize_check(
                CheckResult(
                    "x",
                    "test",
                    Status.WARNING,
                    "English",
                    message_key=key,
                    message_params={"tool": "Tool"},
                ),
                "zh-TW",
            )
            self.assertEqual(result.message, pair[1].format(tool="Tool"), key)
            english = localize_check(
                CheckResult(
                    "x",
                    "test",
                    Status.WARNING,
                    "Fallback",
                    message_key=key,
                    message_params={"tool": "Tool"},
                ),
                "en",
            )
            self.assertEqual(english.message, pair[0].format(tool="Tool"), key)

    def test_doctor_import_with_bytecode_disabled_creates_no_cache(self):
        source = Path(__file__).parents[1] / "setup_cli"
        with tempfile.TemporaryDirectory() as directory:
            copied = Path(directory) / "setup_cli"
            shutil.copytree(
                source, copied, ignore=shutil.ignore_patterns("__pycache__")
            )
            code = (
                f"import sys; sys.path.insert(0, {str(Path(directory))!r}); "
                "import setup_cli.doctor"
            )
            result = subprocess.run(
                [sys.executable, "-B", "-c", code],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(list(copied.rglob("__pycache__")))

    def test_rich_dynamic_markup_and_control_characters_are_plain_text(self):
        output = io.StringIO()
        report = DoctorReport(
            {},
            [
                CheckResult(
                    "tool.node",
                    "tool",
                    Status.PASS,
                    "[bold red]fake\x1b[2J /Users/synthetic-user/secret.txt",
                    model_name="[link]model",
                ),
                CheckResult(
                    "model.path",
                    "provider",
                    Status.WARNING,
                    "Path-like model name",
                    model_name="/opt/local/synthetic-user/models/private",
                ),
                CheckResult(
                    "model.windows_path",
                    "provider",
                    Status.WARNING,
                    "Windows path-like model name",
                    model_name=r"C:\Users\synthetic-user\models\private",
                ),
                CheckResult(
                    "model.registry",
                    "provider",
                    Status.PASS,
                    "Registry model",
                    model_name="registry.example:5000/team/model:Q4",
                ),
            ],
        )
        render_terminal(
            report,
            "en",
            Console(file=output, force_terminal=True, color_system="truecolor"),
        )
        value = output.getvalue()
        self.assertIn("[bold red]fake", value)
        self.assertIn("[link]model", value)
        self.assertNotIn("\x1b[2J", value)
        self.assertNotIn("tool.node", value)
        self.assertNotIn("synthetic-user", value)
        self.assertIn("[local path omitted]", value)
        self.assertIn("registry.example:5000/team/model:Q4", value)

    def test_localized_headers_and_names(self):
        output = io.StringIO()
        report = DoctorReport(
            {}, [CheckResult("platform.support", "platform", Status.PASS, "Supported")]
        )
        render_terminal(report, "zh-TW", Console(file=output, force_terminal=False))
        value = output.getvalue()
        for label in ("檢查項目", "狀態", "詳細資訊", "平台支援"):
            self.assertIn(label, value)
        self.assertNotIn("platform.support", value)
        english_output = io.StringIO()
        render_terminal(
            report, "en", Console(file=english_output, force_terminal=False)
        )
        for label in ("Check", "Status", "Details", "Platform Support"):
            self.assertIn(label, english_output.getvalue())

    @patch(
        "setup_cli.doctor.LocalDeployment.diagnose",
        return_value=(
            {},
            [CheckResult("required", "tool", Status.SKIPPED, "unknown", required=True)],
        ),
    )
    def test_cli_exit_code_three(self, _diagnose):
        with patch("builtins.print"):
            self.assertEqual(main(["--format", "json"]), 3)

    @patch(
        "setup_cli.doctor.LocalDeployment.diagnose",
        return_value=(
            {},
            [CheckResult("required", "tool", Status.FAIL, "missing", required=True)],
        ),
    )
    def test_cli_exit_code_one(self, _diagnose):
        with patch("builtins.print"):
            self.assertEqual(main(["--format", "json"]), 1)

    @patch(
        "setup_cli.doctor.LocalDeployment.diagnose",
        return_value=(
            {},
            [CheckResult("required", "tool", Status.PASS, "available", required=True)],
        ),
    )
    def test_cli_exit_code_zero(self, _diagnose):
        with patch("builtins.print"):
            self.assertEqual(main(["--format", "json"]), 0)

    @patch(
        "setup_cli.doctor.LocalDeployment.diagnose",
        side_effect=RuntimeError("sensitive"),
    )
    def test_internal_error_exit_code_and_redaction(self, _diagnose):
        output = io.StringIO()
        with patch("sys.stdout", output):
            self.assertEqual(main(["--format", "json"]), 2)
        self.assertNotIn("sensitive", output.getvalue())

    def test_cli_default_invocation_keeps_repository_root_and_text_output(self):
        doctor_module = sys.modules["setup_cli.doctor"]
        expected_root = Path(doctor_module.__file__).resolve().parents[3]
        with (
            patch(
                "setup_cli.doctor.LocalDeployment.diagnose", return_value=({}, [])
            ) as diagnose,
            patch("setup_cli.ui.terminal.render_terminal") as render,
        ):
            self.assertEqual(main([]), 0)
        diagnose.assert_called_once_with(expected_root)
        render.assert_called_once()


if __name__ == "__main__":
    unittest.main()
