"""load_settings() — .claude/bg-monitor.local.md, tarea 16.

Patrón "plugin-settings" de Claude Code: frontmatter YAML entre '---' en un
fichero por-PROYECTO (bajo el cwd desde el que se lanza el CLI/servidor),
gestionado a mano por el usuario, NUNCA versionado (ver .gitignore). El
plugin es stdlib puro (ver CLAUDE.md), así que el parser de load_settings()
es artesanal a propósito -- nada de `import yaml`.

PRECEDENCIA que este fichero fija con tests, no sólo con el docstring de
load_settings(): explícito (CLI / parámetro) > settings file > default de
fábrica. Los tests de precedencia DRIVEAN main() de verdad (via run_cli, el
mismo helper que ya usa test_agent.py) y flat_items() -- nunca sólo
load_settings() a solas -- porque el bug real que esto puede esconder está en
la resolución del argparse (un default mal puesto que nunca deja distinguir
"no me lo pasaron" de "me pasaron el valor por defecto"), no en el parser de
frontmatter.

Nunca se toca el `.claude` real del repo/proyecto: cada test usa un cwd
temporal propio (tempfile) y pasa `cwd=` explícito a load_settings(), o
monkeypatchea os.getcwd() vía os.chdir() sólo dentro de un tmpdir, siempre
restaurado en el finally.
"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

import fixtures

web = fixtures.load_web()
ws = web.ws


def _write_settings(cwd, text):
    path = os.path.join(cwd, ".claude", "bg-monitor.local.md")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


def _defaults():
    return {
        "port": ws.DEFAULT_PORT,
        "active_window_sec": ws.ACTIVE_WINDOW_SEC,
        "agent_silent_sec": ws.AGENT_SILENT_SEC,
        "tmp_root": None,
        "history_limit": ws.DEFAULT_HISTORY_LIMIT,
        "task_running_sec": ws.TASK_RUNNING_SEC,
    }


class TmpCwdCase(unittest.TestCase):
    """Un cwd temporal propio por test, nunca el .claude real del repo."""

    def setUp(self):
        self.cwd = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.cwd, ignore_errors=True)


# --- fichero AUSENTE ---------------------------------------------------
class TestFileAbsent(TmpCwdCase):
    def test_no_claude_dir_at_all(self):
        self.assertEqual(ws.load_settings(cwd=self.cwd), _defaults())

    def test_claude_dir_exists_but_no_settings_file(self):
        os.makedirs(os.path.join(self.cwd, ".claude"))
        self.assertEqual(ws.load_settings(cwd=self.cwd), _defaults())

    def test_cwd_default_is_os_getcwd(self):
        # sin cwd= explícito, usa os.getcwd() -- un dir temporal vacío sin
        # .claude/bg-monitor.local.md da defaults igual que con cwd= pasado.
        old = os.getcwd()
        os.chdir(self.cwd)
        try:
            self.assertEqual(ws.load_settings(), _defaults())
        finally:
            os.chdir(old)


# --- fichero BIEN formado -----------------------------------------------
class TestWellFormed(TmpCwdCase):
    def test_all_fields_set(self):
        _write_settings(self.cwd, """---
port: 9999
active_window_sec: 60
agent_silent_sec: 120
tmp_root: /custom/tmp
history_limit: 5
task_running_sec: 90
---

# Notas
Cuerpo markdown que load_settings() ignora.
""")
        got = ws.load_settings(cwd=self.cwd)
        self.assertEqual(got, {
            "port": 9999,
            "active_window_sec": 60,
            "agent_silent_sec": 120,
            "tmp_root": "/custom/tmp",
            "history_limit": 5,
            "task_running_sec": 90,
        })

    def test_int_coercion_quoted_and_unquoted(self):
        _write_settings(self.cwd, '---\nport: "9001"\nactive_window_sec: 42\n---\n')
        got = ws.load_settings(cwd=self.cwd)
        self.assertEqual(got["port"], 9001)
        self.assertIsInstance(got["port"], int)
        self.assertEqual(got["active_window_sec"], 42)
        self.assertIsInstance(got["active_window_sec"], int)

    def test_single_quoted_tmp_root_stripped(self):
        _write_settings(self.cwd, "---\ntmp_root: '/a/b'\n---\n")
        self.assertEqual(ws.load_settings(cwd=self.cwd)["tmp_root"], "/a/b")

    def test_no_body_still_parses_frontmatter(self):
        _write_settings(self.cwd, "---\nport: 1234\n---\n")
        self.assertEqual(ws.load_settings(cwd=self.cwd)["port"], 1234)


# --- fichero MAL formado / PARCIAL --------------------------------------
class TestMalformedPartial(TmpCwdCase):
    def test_bad_field_defaults_good_field_honored(self):
        _write_settings(self.cwd,
                        "---\nport: not-a-number\nactive_window_sec: 42\n---\n")
        got = ws.load_settings(cwd=self.cwd)
        self.assertEqual(got["port"], ws.DEFAULT_PORT)   # malformado -> default
        self.assertEqual(got["active_window_sec"], 42)   # bueno -> honrado

    def test_float_string_port_is_malformed(self):
        _write_settings(self.cwd, "---\nport: 8080.5\n---\n")
        self.assertEqual(ws.load_settings(cwd=self.cwd)["port"], ws.DEFAULT_PORT)

    def test_unknown_keys_ignored(self):
        _write_settings(self.cwd, "---\nfoo: bar\nport: 1234\n---\n")
        got = ws.load_settings(cwd=self.cwd)
        self.assertEqual(got["port"], 1234)
        self.assertNotIn("foo", got)

    def test_empty_frontmatter_all_defaults(self):
        _write_settings(self.cwd, "---\n---\n")
        self.assertEqual(ws.load_settings(cwd=self.cwd), _defaults())

    def test_missing_closing_marker_all_defaults(self):
        # nunca cierra el frontmatter -> no se puede confiar en nada de él
        _write_settings(self.cwd, "---\nport: 1234\nactive_window_sec: 42\n")
        self.assertEqual(ws.load_settings(cwd=self.cwd), _defaults())

    def test_blank_and_commentless_lines_skipped(self):
        _write_settings(self.cwd, "---\n\nport: 1234\n\n---\n")
        self.assertEqual(ws.load_settings(cwd=self.cwd)["port"], 1234)


# --- tmp_root: traversal ---------------------------------------------------
class TestTmpRootTraversal(TmpCwdCase):
    def test_dotdot_rejected(self):
        _write_settings(self.cwd, "---\ntmp_root: ../evil\n---\n")
        self.assertIsNone(ws.load_settings(cwd=self.cwd)["tmp_root"])

    def test_dotdot_nested_rejected(self):
        _write_settings(self.cwd, "---\ntmp_root: /safe/../../evil\n---\n")
        self.assertIsNone(ws.load_settings(cwd=self.cwd)["tmp_root"])

    def test_dotdot_windows_style_rejected(self):
        _write_settings(self.cwd, "---\ntmp_root: ..\\evil\n---\n")
        self.assertIsNone(ws.load_settings(cwd=self.cwd)["tmp_root"])

    def test_clean_absolute_path_accepted(self):
        _write_settings(self.cwd, "---\ntmp_root: /safe/place\n---\n")
        self.assertEqual(ws.load_settings(cwd=self.cwd)["tmp_root"], "/safe/place")

    def test_empty_tmp_root_value_defaults_to_none(self):
        _write_settings(self.cwd, "---\ntmp_root:\n---\n")
        self.assertIsNone(ws.load_settings(cwd=self.cwd)["tmp_root"])


# --- ilegible / bytes raros: nunca lanza ------------------------------------
class TestUnreadableOrOddBytes(TmpCwdCase):
    def test_invalid_utf8_bytes_never_raise(self):
        path = os.path.join(self.cwd, ".claude", "bg-monitor.local.md")
        os.makedirs(os.path.dirname(path))
        with open(path, "wb") as fh:
            fh.write(b"---\nport: 1234\n\xff\xfe garbage \x00\n---\n")
        got = ws.load_settings(cwd=self.cwd)  # no debe lanzar
        self.assertIn("port", got)

    def test_settings_path_is_a_directory_not_a_file(self):
        # el nombre del fichero de settings existe pero es un directorio ->
        # open() lanza OSError (IsADirectoryError es subclase de OSError)
        path = os.path.join(self.cwd, ".claude", "bg-monitor.local.md")
        os.makedirs(path)
        self.assertEqual(ws.load_settings(cwd=self.cwd), _defaults())

    def test_completely_random_bytes_no_frontmatter(self):
        path = os.path.join(self.cwd, ".claude", "bg-monitor.local.md")
        os.makedirs(os.path.dirname(path))
        with open(path, "wb") as fh:
            fh.write(os.urandom(256))
        got = ws.load_settings(cwd=self.cwd)  # no debe lanzar
        self.assertEqual(got["port"], ws.DEFAULT_PORT)


class TestDefaultsUseRealConstants(unittest.TestCase):
    def test_port_default_mirrors_bg_web(self):
        # bg-monitor.DEFAULT_PORT es un mirror LITERAL de bg-web.DEFAULT_PORT
        # (bg-web importa bg-monitor, no al revés -- ver bg-web.py _load_ws());
        # este test es la comprobación de que no diverjan.
        self.assertEqual(ws.DEFAULT_PORT, web.DEFAULT_PORT)

    def test_defaults_pull_from_module_constants_not_hardcoded(self):
        with tempfile.TemporaryDirectory() as tmp:
            got = ws.load_settings(cwd=tmp)
        self.assertEqual(got["active_window_sec"], ws.ACTIVE_WINDOW_SEC)
        self.assertEqual(got["agent_silent_sec"], ws.AGENT_SILENT_SEC)
        self.assertEqual(got["history_limit"], ws.DEFAULT_HISTORY_LIMIT)
        self.assertEqual(got["task_running_sec"], ws.TASK_RUNNING_SEC)

    def test_history_limit_default_is_30(self):
        # tarea 17/v0.4.0: valor de fábrica documentado explícitamente, no
        # sólo "lo que diga la constante" -- si alguien cambia
        # DEFAULT_HISTORY_LIMIT sin querer, este test lo dice claro.
        self.assertEqual(ws.DEFAULT_HISTORY_LIMIT, 30)

    def test_task_running_sec_default_is_300(self):
        # tarea 18/v0.4.x: mismo criterio que test_history_limit_default_is_30
        # -- valor de fábrica documentado explícitamente, no sólo "lo que
        # diga la constante".
        self.assertEqual(ws.TASK_RUNNING_SEC, 300)


class TestHistoryLimitField(TmpCwdCase):
    """history_limit (tarea 17/v0.4.0): mismo parser entero que port/
    active_window_sec/agent_silent_sec (_SETTINGS_INT_FIELDS) -- coercion,
    malformado -> default, sin más reglas propias."""

    def test_set_via_settings_file(self):
        _write_settings(self.cwd, "---\nhistory_limit: 7\n---\n")
        got = ws.load_settings(cwd=self.cwd)
        self.assertEqual(got["history_limit"], 7)
        self.assertIsInstance(got["history_limit"], int)

    def test_quoted_value_coerced(self):
        _write_settings(self.cwd, '---\nhistory_limit: "12"\n---\n')
        self.assertEqual(ws.load_settings(cwd=self.cwd)["history_limit"], 12)

    def test_malformed_value_falls_back_to_default(self):
        _write_settings(self.cwd, "---\nhistory_limit: not-a-number\n---\n")
        got = ws.load_settings(cwd=self.cwd)
        self.assertEqual(got["history_limit"], ws.DEFAULT_HISTORY_LIMIT)


class TestTaskRunningSecField(TmpCwdCase):
    """task_running_sec (tarea 18/v0.4.x): mismo parser entero que
    history_limit/port/active_window_sec/agent_silent_sec
    (_SETTINGS_INT_FIELDS) -- coercion, malformado -> default, sin más
    reglas propias."""

    def test_set_via_settings_file(self):
        _write_settings(self.cwd, "---\ntask_running_sec: 90\n---\n")
        got = ws.load_settings(cwd=self.cwd)
        self.assertEqual(got["task_running_sec"], 90)
        self.assertIsInstance(got["task_running_sec"], int)

    def test_quoted_value_coerced(self):
        _write_settings(self.cwd, '---\ntask_running_sec: "120"\n---\n')
        self.assertEqual(ws.load_settings(cwd=self.cwd)["task_running_sec"],
                         120)

    def test_malformed_value_falls_back_to_default(self):
        _write_settings(self.cwd,
                        "---\ntask_running_sec: not-a-number\n---\n")
        got = ws.load_settings(cwd=self.cwd)
        self.assertEqual(got["task_running_sec"], ws.TASK_RUNNING_SEC)


# --- PRECEDENCIA: CLI explícito > settings file > default de fábrica -------
def run_cli(*argv):
    """Copiado del helper de test_agent.py: main() en proceso, (stdout, code)."""
    buf = io.StringIO()
    old, code = sys.argv, 0
    sys.argv = ["bg-monitor.py"] + list(argv)
    try:
        with redirect_stdout_ctx(buf):
            ws.main()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    finally:
        sys.argv = old
    return buf.getvalue(), code


def redirect_stdout_ctx(buf):
    return contextlib.redirect_stdout(buf)


class TestPrecedenceMainActiveWindow(TmpCwdCase):
    """--active-window explícito debe ganar SIEMPRE al settings file, y el
    settings file debe ganar al default de fábrica cuando no hay flag.

    Drivea main() de verdad (no sólo load_settings()): espía con qué
    window_sec se llama a discover_active(), que es la función real que
    main() invoca en la vista por defecto -- así el test falla si algún día
    se rompe la resolución del argparse (el centinela default=None), no sólo
    si se rompe el parser de frontmatter.

    _window_used() drivea main() por la vista por defecto SIN --tasks/
    --active/--json, así que desde la tarea 13 esa misma llamada también
    pasa por discover_bg_tasks(). Con tmp_root=None eso autodescubriría la
    base 'claude-*' REAL del sistema (ver _bg_tmp_bases) -- en la máquina de
    desarrollo, tareas de sesiones en curso de verdad. No rompía ESTE test
    porque sólo espía discover_active(), nunca mira contenido de tareas, pero
    seguía siendo una dependencia latente del estado del host (mismo fallo
    que TestLiveViewIncludesSubagentSessions en test_activity.py, mismo
    arreglo: un --tmp-root propio y vacío).
    """

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmproot = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmproot.cleanup)
        self.root = fixtures.build_tree(self.tmp.name)

    def _window_used(self, *argv):
        seen = {}
        real = ws.discover_active

        # silent_sec=... con default: main() (tras F1) llama discover_active()
        # pasando SIEMPRE silent_sec por keyword -- un spy que sólo aceptara
        # (root, window_sec) reventaría con TypeError en cuanto F1 empezó a
        # threadear ese kwarg por este mismo call site.
        def spy(root, window_sec=ws.ACTIVE_WINDOW_SEC,
               silent_sec=ws.AGENT_SILENT_SEC):
            seen["window_sec"] = window_sec
            return real(root, window_sec, silent_sec=silent_sec)

        old_cwd = os.getcwd()
        os.chdir(self.cwd)
        try:
            with unittest.mock.patch.object(ws, "discover_active", spy):
                run_cli("--root", self.root, "--tmp-root", self.tmproot.name,
                        "--markdown", *argv)
        finally:
            os.chdir(old_cwd)
        return seen.get("window_sec")

    def test_no_file_no_flag_uses_builtin_default(self):
        self.assertEqual(self._window_used(), ws.ACTIVE_WINDOW_SEC)

    def test_settings_file_used_when_no_cli_flag(self):
        _write_settings(self.cwd, "---\nactive_window_sec: 55\n---\n")
        self.assertEqual(self._window_used(), 55)

    def test_cli_flag_overrides_settings_file(self):
        _write_settings(self.cwd, "---\nactive_window_sec: 55\n---\n")
        self.assertEqual(self._window_used("--active-window", "999"), 999)

    def test_cli_flag_wins_even_without_settings_file(self):
        self.assertEqual(self._window_used("--active-window", "777"), 777)


class TestPrecedenceFlatItemsTmpRoot(TmpCwdCase):
    """flat_items(): tmp_root explícito > settings file > None (autodetectar).

    'tmp_root explícito' representa aquí el futuro --tmp-root de CLI (tareas
    13/14, ver docstring de flat_items()): quien lo exponga sólo tiene que
    pasar su valor (o None si el usuario no lo puso) a flat_items(), y esta
    resolución ya se encarga del resto.
    """

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = fixtures.build_tree(self.tmp.name)

    def _tmp_root_used(self, explicit_tmp_root):
        seen = {}
        real = ws.discover_bg_tasks

        def spy(tmp_root=None, **kw):
            seen["tmp_root"] = tmp_root
            return real(tmp_root=tmp_root, **kw)

        old_cwd = os.getcwd()
        os.chdir(self.cwd)
        try:
            with unittest.mock.patch.object(ws, "discover_bg_tasks", spy):
                ws.flat_items(self.root, tmp_root=explicit_tmp_root)
        finally:
            os.chdir(old_cwd)
        return seen.get("tmp_root")

    def test_no_file_no_explicit_stays_none_autodetect(self):
        self.assertIsNone(self._tmp_root_used(None))

    def test_settings_file_used_when_explicit_omitted(self):
        target = os.path.join(self.cwd, "custom-tmp-base")
        _write_settings(self.cwd, "---\ntmp_root: %s\n---\n" % target)
        self.assertEqual(self._tmp_root_used(None), target)

    def test_explicit_beats_settings_file(self):
        target = os.path.join(self.cwd, "custom-tmp-base")
        _write_settings(self.cwd, "---\ntmp_root: %s\n---\n" % target)
        explicit = os.path.join(self.cwd, "explicit-tmp-base")
        self.assertEqual(self._tmp_root_used(explicit), explicit)


class TestPrecedenceBgWebPort(TmpCwdCase):
    """bg-web.py main(): --port/--active-window/--tmp-root explícitos ganan
    al settings file, que gana al default de fábrica. No arranca un servidor
    real (sin red aquí): sólo se comprueba la RESOLUCIÓN de args antes de
    bind."""

    def _resolve(self, argv, settings_text=None):
        if settings_text is not None:
            _write_settings(self.cwd, settings_text)
        old_argv, old_cwd = sys.argv, os.getcwd()
        sys.argv = ["bg-web.py"] + list(argv)
        os.chdir(self.cwd)
        captured = {}

        class _FakeServer(object):
            def serve_forever(self_inner):
                pass

        def fake_make_server(root, port, window,
                             silent_sec=ws.AGENT_SILENT_SEC, tmp_root=None,
                             history_limit=ws.DEFAULT_HISTORY_LIMIT,
                             running_sec=ws.TASK_RUNNING_SEC):
            captured["port"] = port
            captured["window"] = window
            captured["silent_sec"] = silent_sec
            captured["tmp_root"] = tmp_root
            captured["history_limit"] = history_limit
            captured["running_sec"] = running_sec
            return _FakeServer()

        try:
            with unittest.mock.patch.object(web, "make_server", fake_make_server):
                web.main()
        finally:
            sys.argv = old_argv
            os.chdir(old_cwd)
        return captured

    def test_no_file_no_flag_uses_builtin_defaults(self):
        got = self._resolve([])
        self.assertEqual(got["port"], web.DEFAULT_PORT)
        self.assertEqual(got["window"], ws.ACTIVE_WINDOW_SEC)
        self.assertEqual(got["silent_sec"], ws.AGENT_SILENT_SEC)
        self.assertIsNone(got["tmp_root"])
        self.assertEqual(got["history_limit"], ws.DEFAULT_HISTORY_LIMIT)
        self.assertEqual(got["running_sec"], ws.TASK_RUNNING_SEC)

    def test_settings_file_used_when_no_flags(self):
        got = self._resolve([], settings_text="---\nport: 9500\n"
                                              "active_window_sec: 33\n"
                                              "agent_silent_sec: 77\n"
                                              "tmp_root: /alt/tmp\n"
                                              "history_limit: 8\n"
                                              "task_running_sec: 45\n---\n")
        self.assertEqual(got["port"], 9500)
        self.assertEqual(got["window"], 33)
        self.assertEqual(got["silent_sec"], 77)
        self.assertEqual(got["running_sec"], 45)
        self.assertEqual(got["tmp_root"], "/alt/tmp")
        self.assertEqual(got["history_limit"], 8)

    def test_cli_flags_override_settings_file(self):
        got = self._resolve(["--port", "9600", "--active-window", "44",
                             "--tmp-root", "/cli/tmp"],
                            settings_text="---\nport: 9500\n"
                                          "active_window_sec: 33\n"
                                          "tmp_root: /alt/tmp\n---\n")
        self.assertEqual(got["port"], 9600)
        self.assertEqual(got["window"], 44)
        self.assertEqual(got["tmp_root"], "/cli/tmp")

    def test_cli_tmp_root_flag_alone_overrides_the_settings_file(self):
        got = self._resolve(["--tmp-root", "/cli/only"],
                            settings_text="---\ntmp_root: /alt/tmp\n---\n")
        self.assertEqual(got["tmp_root"], "/cli/only")


# --- F1 (revisión coordinador): agent_silent_sec debe CAMBIAR de verdad la
# clasificación running/silent de un agente real -- no basta con que
# load_settings() lo parsee. -------------------------------------------------
_LIVE_PROJ = "-home-user-proj"
_LIVE_SESS = "sess-silenttest"
_LIVE_RUN = "wf_silenttest01"
_LIVE_AID = "asilenttest1"


def _build_live_run_with_one_agent(root):
    """Un run VIVO mínimo con UN agente, bajo `root` (sin journal final, así
    que discover_active() lo censa). Devuelve la ruta del transcript del
    agente, para envejecer su mtime con fixtures.age_files() y así separar
    "está corriendo" de "no ha escrito nada hace rato" -- ver test_censo.py,
    mismo patrón (TS fijo + age_files, el mtime real manda sobre la fecha
    interna del registro)."""
    d = os.path.join(root, _LIVE_PROJ, _LIVE_SESS, "subagents", "workflows",
                     _LIVE_RUN)
    fixtures._w(os.path.join(d, "journal.jsonl"),
               fixtures.jl({"type": "started", "key": "k-" + _LIVE_AID,
                            "agentId": _LIVE_AID}))
    ts = "2026-07-23T10:00:00.000Z"
    transcript_path = os.path.join(d, "agent-%s.jsonl" % _LIVE_AID)
    fixtures._w(transcript_path, fixtures.jl(
        {"type": "user", "agentId": _LIVE_AID,
         "message": {"role": "user", "content": "haz algo"},
         "timestamp": ts},
        {"type": "assistant", "agentId": _LIVE_AID,
         "message": {"usage": {"output_tokens": 10},
                     "content": [{"type": "tool_use", "id": "t0",
                                  "name": "Read",
                                  "input": {"file_path": "/x.py"}}]},
         "timestamp": ts}))
    fixtures._w(os.path.join(d, "agent-%s.meta.json" % _LIVE_AID),
               json.dumps({"agentType": "workflow-subagent"}))
    return transcript_path


class TestAgentSilentSecEffect(TmpCwdCase):
    """agent_silent_sec del settings file tiene que cambiar de verdad si un
    agente sale 'running' o 'silent' -- no basta con que load_settings() lo
    parsee, tiene que llegar hasta live_agent_state() a través de main() ->
    discover_active()/flat_agents(). Drivea main() de verdad ('--agents
    --json', que expone 'state' por agente) sobre un run vivo real cuyo único
    agente se envejece a un punto FIJO (STALE_S) que cae a un lado u otro del
    umbral según qué agent_silent_sec esté activo -- MISMOS ficheros en disco
    en los tres tests, sólo cambia el settings file.
    """

    STALE_S = 200  # entre el settings pequeño (50s) y el grande (3600s) de abajo

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        transcript_path = _build_live_run_with_one_agent(self.root)
        fixtures.age_files(self.STALE_S, transcript_path)

    def _agent_state(self):
        old_cwd = os.getcwd()
        os.chdir(self.cwd)
        try:
            out, code = run_cli("--root", self.root, "--json", "--agents")
        finally:
            os.chdir(old_cwd)
        self.assertEqual(code, 0)
        entries = json.loads(out)
        hits = [e for e in entries if e.get("agentId") == _LIVE_AID]
        self.assertEqual(len(hits), 1,
                         "esperaba exactamente 1 entrada para %s en %r"
                         % (_LIVE_AID, entries))
        return hits[0]["state"]

    def test_default_no_settings_file_stale_agent_is_running(self):
        # STALE_S (200s) < AGENT_SILENT_SEC de fábrica (600s) -> 'running'
        self.assertLess(self.STALE_S, ws.AGENT_SILENT_SEC)
        self.assertEqual(self._agent_state(), "running")

    def test_settings_file_lowers_threshold_flips_to_silent(self):
        # agent_silent_sec MENOR que STALE_S reclasifica el MISMO agente, con
        # los MISMOS ficheros en disco, a 'silent' -- la prueba de que el
        # valor viaja de verdad hasta live_agent_state(), no sólo hasta
        # load_settings().
        _write_settings(self.cwd, "---\nagent_silent_sec: 50\n---\n")
        self.assertGreater(self.STALE_S, 50)
        self.assertEqual(self._agent_state(), "silent")

    def test_settings_file_raises_threshold_stays_running(self):
        # agent_silent_sec MAYOR que STALE_S (y que el default de fábrica)
        # también se respeta -- no sólo el sentido "hacerlo más agresivo".
        _write_settings(self.cwd, "---\nagent_silent_sec: 3600\n---\n")
        self.assertEqual(self._agent_state(), "running")


if __name__ == "__main__":
    unittest.main()
