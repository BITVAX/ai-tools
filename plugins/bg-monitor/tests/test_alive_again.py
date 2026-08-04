"""Un agente que ESCRIBE no está terminado, diga lo que diga el `result`.

El bug, medido en el árbol real (2026-08-04): `agent-abdf34cf8ce4295cd.jsonl`
había escrito hace **4,8 s** y seguía creciendo, y `/api/index` lo daba como
`done`; la sesión entera decía `running: 0, done: 7`. En el dashboard eso es
un punto verde que nunca parpadea aunque la «última actividad» sí se
actualice — exactamente lo que se veía.

Causa: la sesión padre tenía un `tool_result` para su `toolUseId` (el agente
había terminado un turno) y el transcript **siguió creciendo después** (había
hasta un `queue-operation` con ese id: el agente se retomó). El plugin trataba
«hubo result» como veredicto definitivo y permanente, así que un agente que
revive se quedaba `done` para siempre.

La regla correcta es la doctrina que este plugin ya predica en todo lo demás:
**el transcript es la verdad, el journal/la sesión padre sólo cuentan quién
registró un result**. Un `result` sólo sigue en pie mientras el agente no haya
escrito DESPUÉS de él. Si escribió después, ese result es de un turno anterior
y el estado vuelve a decidirlo el reloj (running/silent).

El grace existe porque el orden normal al terminar es: el agente escribe su
último registro y ACTO SEGUIDO la sesión padre escribe el tool_result. Sin
margen, cualquier jitter de relojes resucitaría agentes recién terminados.
"""
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout

import fixtures

ws = fixtures.load_web().ws

TUID = "toolu_01FYqtwjhncb4hU82vZsrKrV"


def run_cli(*argv):
    buf = io.StringIO()
    old, code = sys.argv, 0
    sys.argv = ["bg-monitor.py"] + list(argv)
    try:
        with redirect_stdout(buf):
            ws.main()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 0
    finally:
        sys.argv = old
    return buf.getvalue(), code


class TestResultStillStands(unittest.TestCase):
    """La regla, aislada: ¿sigue en pie el `result` de este agente?

    Hacen falta las DOS condiciones para tumbarlo (escribió hace poco Y
    después del result). Que la segunda sola no basta es una MEDICIÓN sobre el
    árbol real: los ocho subagentes de una sesión habían escrito después de su
    result —entre +12 s y +1220 s— y seis llevaban horas terminados.
    """

    NOW = 1_000_000.0

    def stands(self, wrote_ago, result_ago, window=600):
        return ws.result_still_stands({"last_write": self.NOW - wrote_ago},
                                      self.NOW - result_ago, now=self.NOW,
                                      window=window)

    def test_writing_now_after_an_old_result_does_not_stand(self):
        # el caso del bug: escribió hace 5 s, su result se apuntó hace 34 min
        self.assertFalse(self.stands(wrote_ago=5, result_ago=2050))

    def test_wrote_after_the_result_but_long_ago_stands(self):
        # el caso medido: +1220 s respecto al result, pero mudo desde hace 15h
        self.assertTrue(self.stands(wrote_ago=54000, result_ago=55220))

    def test_recent_write_that_predates_the_result_stands(self):
        # escribió hace 20 s y el result se apuntó hace 10: terminó
        self.assertTrue(self.stands(wrote_ago=20, result_ago=10))

    def test_a_write_within_the_grace_still_stands(self):
        """El agente escribe su último registro y la sesión padre apunta el
        result un instante DESPUÉS; al revés por jitter no puede resucitarlo."""
        self.assertTrue(self.stands(wrote_ago=ws.RESUME_GRACE_SEC - 1,
                                    result_ago=ws.RESUME_GRACE_SEC))

    def test_the_window_is_the_silence_threshold_by_default(self):
        """Justo dentro de la ventana revive; justo fuera, no."""
        self.assertFalse(self.stands(wrote_ago=599, result_ago=5000,
                                     window=600))
        self.assertTrue(self.stands(wrote_ago=601, result_ago=5000,
                                    window=600))

    def test_without_a_result_clock_it_stands(self):
        """Sin fecha del result no se sabe si el agente escribió después: se
        mantiene lo que consta (terminado), no se inventa una resurrección."""
        self.assertTrue(ws.result_still_stands({"last_write": self.NOW}, None,
                                               now=self.NOW))

    def test_without_a_transcript_clock_it_stands(self):
        self.assertTrue(ws.result_still_stands({}, self.NOW - 10,
                                               now=self.NOW))


class TestParentSessionResultTimes(unittest.TestCase):
    """La fecha del result sale del registro de la sesión padre."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "sess.jsonl")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, *objs):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(fixtures.jl(*objs))

    def test_timestamp_is_indexed_per_tool_use_id(self):
        self.write({"type": "user", "timestamp": "2026-08-04T10:00:00.000Z",
                    "message": {"role": "user", "content": [
                        {"type": "tool_result", "tool_use_id": TUID}]}})
        times = ws.session_tool_result_times(self.path)
        self.assertEqual(times[TUID],
                         ws.parse_ts("2026-08-04T10:00:00.000Z"))

    def test_a_result_without_timestamp_is_present_with_no_clock(self):
        """Presente (terminó) pero sin fecha: None, no ausente. Ausente
        significaría «no terminó», que es otra cosa."""
        self.write({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": TUID}]}})
        times = ws.session_tool_result_times(self.path)
        self.assertIn(TUID, times)
        self.assertIsNone(times[TUID])

    def test_the_set_view_still_works(self):
        """session_tool_results() sigue devolviendo un set: es el contrato que
        usan los otros llamadores."""
        self.write({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": TUID}]}})
        self.assertIn(TUID, ws.session_tool_results(self.path))


class TestLiveSessionEndToEnd(unittest.TestCase):
    """El caso REAL, reproducido: result hace 10 min, transcript escrito hace
    5 s. Antes: done=1, running=0 (punto verde que no parpadea)."""

    CWD = "-home-user-proj"
    SESS = "sess-viva"
    AID = "aresucitado1"

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.sub = os.path.join(self.root, self.CWD, self.SESS, "subagents")
        os.makedirs(self.sub)
        self.now = time.time()
        self.result_at = self.now - 600
        self.transcript = os.path.join(self.sub, f"agent-{self.AID}.jsonl")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def build(self, last_write_ago):
        """result hace 10 min; último registro del transcript hace N s."""
        iso = lambda t: (fixtures.time.strftime("%Y-%m-%dT%H:%M:%S",
                                                fixtures.time.gmtime(t))
                         + ".000Z")
        with open(os.path.join(self.root, self.CWD, f"{self.SESS}.jsonl"),
                  "w", encoding="utf-8") as fh:
            fh.write(fixtures.jl(
                {"type": "user", "timestamp": iso(self.result_at),
                 "message": {"role": "user", "content": [
                     {"type": "tool_result", "tool_use_id": TUID}]}}))
        with open(self.transcript, "w", encoding="utf-8") as fh:
            fh.write(fixtures.jl(
                {"type": "user", "timestamp": iso(self.now - 3600),
                 "message": {"role": "user", "content": [
                     {"type": "text", "text": "Implement task 2"}]}},
                {"type": "assistant",
                 "timestamp": iso(self.now - last_write_ago),
                 "message": {"role": "assistant", "content": [
                     {"type": "tool_use", "name": "Edit",
                      "input": {"file_path": "x.ts"}}]}}))
        with open(os.path.join(self.sub, f"agent-{self.AID}.meta.json"),
                  "w", encoding="utf-8") as fh:
            json.dump({"agentType": "general-purpose", "toolUseId": TUID,
                       "description": "Implement Task 2"}, fh)
        fixtures.age_files(last_write_ago, self.transcript)

    def session(self):
        got = ws.discover_subagent_sessions(self.root, 1800)
        self.assertEqual(len(got), 1, "la sesión debería estar viva")
        return got[0]

    def test_writing_after_its_result_is_running_not_done(self):
        self.build(last_write_ago=5)
        s = self.session()
        self.assertEqual(s["running"], [self.AID])
        self.assertNotIn(self.AID, s["done"])
        self.assertEqual(s["agents"][0]["bucket"], "running")

    def test_a_genuinely_finished_agent_stays_done(self):
        """Lo escrito ANTES del result no resucita a nadie: el agente escribió
        hace 20 min y su result se apuntó hace 10."""
        self.build(last_write_ago=1200)
        s = self.session()
        self.assertEqual(s["running"], [])
        self.assertIn(self.AID, s["done"])
        self.assertEqual(s["agents"][0]["bucket"], "done")

    def test_wrote_after_its_result_but_long_ago_is_done(self):
        """La otra mitad de la regla, y la que evita marcar 'sin noticias' a
        media sesión: escribió DESPUÉS del result (que se apuntó con retraso,
        como pasa de verdad) pero lleva 20 min mudo. Lo que consta es que
        terminó, y es lo mejor que hay."""
        self.result_at = self.now - 3000
        self.build(last_write_ago=1200)
        s = self.session()
        self.assertEqual(s["silent"], [])
        self.assertIn(self.AID, s["done"])

    def test_the_api_payload_agrees(self):
        self.build(last_write_ago=5)
        out, code = run_cli("--root", self.root, "--json", "--subagents")
        self.assertEqual(code, 0)
        d = json.loads(out)[0]
        self.assertEqual(d["counts"]["running"], 1)
        self.assertEqual(d["counts"]["done"], 0)
        self.assertEqual(d["agents"][0]["state"], "running")


class TestNewestFirst(unittest.TestCase):
    """Las listas se leen como un LOG: lo último arriba.

    Deroga a propósito el orden anterior (por primer timestamp, ascendente).
    Sigue siendo estable entre repintados: la clave es la última escritura,
    que sólo cambia cuando el agente escribe de verdad — y entonces subir al
    principio es precisamente lo que se quiere ver.
    """

    CWD = "-home-user-proj"
    SESS = "sess-orden"

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.sub = os.path.join(self.root, self.CWD, self.SESS, "subagents")
        os.makedirs(self.sub)
        now = time.time()
        with open(os.path.join(self.root, self.CWD, f"{self.SESS}.jsonl"),
                  "w", encoding="utf-8") as fh:
            fh.write("")
        # tres agentes: el que escribió hace 5 s tiene que salir el primero
        for aid, ago in (("aviejo", 900), ("anuevo", 5), ("amedio", 300)):
            p = os.path.join(self.sub, f"agent-{aid}.jsonl")
            iso = fixtures.time.strftime(
                "%Y-%m-%dT%H:%M:%S", fixtures.time.gmtime(now - ago)) + ".000Z"
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(fixtures.jl(
                    {"type": "assistant", "timestamp": iso,
                     "message": {"role": "assistant", "content": [
                         {"type": "text", "text": aid}]}}))
            fixtures.age_files(ago, p)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_session_agents_are_newest_first(self):
        s = ws.discover_subagent_sessions(self.root, 1800)[0]
        self.assertEqual(s["order"], ["anuevo", "amedio", "aviejo"])

    def test_order_is_stable_between_consecutive_calls(self):
        first = ws.discover_subagent_sessions(self.root, 1800)[0]["order"]
        for _ in range(3):
            self.assertEqual(
                ws.discover_subagent_sessions(self.root, 1800)[0]["order"],
                first)

    def test_flat_agents_are_newest_first(self):
        flat = ws.flat_agents(self.root, 1800)
        self.assertEqual([e["agentId"] for e in flat],
                         ["anuevo", "amedio", "aviejo"])


if __name__ == "__main__":
    unittest.main()
