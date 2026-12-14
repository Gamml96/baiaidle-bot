import json
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from baiaidle.arena import (
    parse_json_result,
    extract_execute_result,
    open_arena_tab,
    close_arena_modal,
    read_arena_status,
    ensure_fight_tab,
    buy_attack_charge,
    start_arena_fight,
    challenge_friend_vip,
    switch_arena_tab,
    get_arena_history,
    arena_quick_fight,
)


def _res(value):
    return {"result": {"result": {"value": value}}}


class TestArenaParsers(unittest.TestCase):

    def test_extract_execute_result(self):
        self.assertEqual(extract_execute_result(_res("hello")), "hello")
        self.assertEqual(extract_execute_result(_res(True)), True)
        self.assertEqual(extract_execute_result(_res(42)), 42)

    def test_parse_json_result(self):
        self.assertEqual(parse_json_result(_res('{"a": 1}')), {"a": 1})
        self.assertIsNone(parse_json_result(_res("not json")))


class TestArenaNavigation(unittest.IsolatedAsyncioTestCase):

    async def test_open_arena_tab_success(self):
        tab = MagicMock()
        calls = [
            _res("tab-arena"),  # click tab
            _res(json.dumps({"visible": False})),  # poll 1
            _res(json.dumps({"visible": True})),   # poll 2
        ]
        idx = 0
        async def mock_exec(js):
            nonlocal idx
            r = calls[idx]; idx += 1; return r
        tab.execute_script = AsyncMock(side_effect=mock_exec)
        
        success = await open_arena_tab(tab, timeout=2.0)
        self.assertTrue(success)

    async def test_open_arena_tab_timeout(self):
        tab = MagicMock()
        tab.execute_script = AsyncMock(return_value=_res("tab-arena"))
        # Polling sempre retorna hidden
        poll_res = _res(json.dumps({"visible": False}))
        call_count = 0
        async def mock_exec(js):
            nonlocal call_count
            call_count += 1
            if call_count == 1: return _res("tab-arena")
            return poll_res
        tab.execute_script = AsyncMock(side_effect=mock_exec)
        
        success = await open_arena_tab(tab, timeout=0.4)
        self.assertFalse(success)

    async def test_close_arena_modal(self):
        tab = MagicMock()
        tab.execute_script = AsyncMock(return_value=_res(True))
        await close_arena_modal(tab)
        tab.execute_script.assert_called()


class TestArenaStatus(unittest.IsolatedAsyncioTestCase):

    async def test_read_arena_status(self):
        payload = {
            "ok": True, "elo": 1191, "league": "Prata", "next_league": "Ouro",
            "next_gap": 59, "next_progress": 61, "w": 23, "d": 8, "e": 0,
            "has_charges": True, "charges_text": "Atacar", "can_friend_challenge": True,
            "buy_price": "Comprar carga · 200kk", "active_tab": "fight"
        }
        tab = MagicMock()
        tab.execute_script = AsyncMock(return_value=_res(json.dumps(payload)))
        status = await read_arena_status(tab)
        self.assertEqual(status["elo"], 1191)
        self.assertEqual(status["league"], "Prata")
        self.assertTrue(status["has_charges"])

    async def test_read_arena_status_no_charges(self):
        payload = {"ok": True, "has_charges": False, "charges_text": "Sem cargas de ataque"}
        tab = MagicMock()
        tab.execute_script = AsyncMock(return_value=_res(json.dumps(payload)))
        status = await read_arena_status(tab)
        self.assertFalse(status["has_charges"])


class TestArenaActions(unittest.IsolatedAsyncioTestCase):

    async def test_ensure_fight_tab(self):
        tab = MagicMock()
        tab.execute_script = AsyncMock(return_value=_res(True))
        self.assertTrue(await ensure_fight_tab(tab))

    async def test_buy_attack_charge(self):
        tab = MagicMock()
        tab.execute_script = AsyncMock(return_value=_res(True))
        self.assertTrue(await buy_attack_charge(tab))

    async def test_start_arena_fight_has_charges(self):
        tab = MagicMock()
        # ensure_fight_tab + read_status + click attack
        calls = [
            _res(True),  # ensure_fight_tab
            _res(json.dumps({"ok": True, "has_charges": True, "elo": 1191})),  # read_status
            _res(True),  # click attack
        ]
        idx = 0
        async def mock_exec(js):
            nonlocal idx
            r = calls[idx]; idx += 1; return r
        tab.execute_script = AsyncMock(side_effect=mock_exec)
        ok, msg = await start_arena_fight(tab, buy_if_needed=False)
        self.assertTrue(ok)

    async def test_start_arena_fight_buys_charge(self):
        tab = MagicMock()
        # ensure_fight_tab + read_status1 + buy_charge + read_status2 + click attack
        calls = [
            _res(True),  # ensure_fight_tab
            _res(json.dumps({"ok": True, "has_charges": False})),  # read_status 1
            _res(True),  # buy_charge
            _res(json.dumps({"ok": True, "has_charges": True})),  # read_status 2
            _res(True),  # click attack
        ]
        idx = 0
        async def mock_exec(js):
            nonlocal idx
            r = calls[idx]; idx += 1; return r
        tab.execute_script = AsyncMock(side_effect=mock_exec)
        ok, msg = await start_arena_fight(tab, buy_if_needed=True)
        self.assertTrue(ok)

    async def test_start_arena_fight_no_charges_no_buy(self):
        tab = MagicMock()
        tab.execute_script = AsyncMock(return_value=_res(json.dumps({"ok": True, "has_charges": False})))
        ok, msg = await start_arena_fight(tab, buy_if_needed=False)
        self.assertFalse(ok)
        self.assertIn("Sem cargas", msg)

    async def test_challenge_friend_vip(self):
        tab = MagicMock()
        tab.execute_script = AsyncMock(return_value=_res(True))
        ok, msg = await challenge_friend_vip(tab)
        self.assertTrue(ok)

    async def test_switch_arena_tab(self):
        tab = MagicMock()
        tab.execute_script = AsyncMock(return_value=_res(True))
        self.assertTrue(await switch_arena_tab(tab, "history"))

    async def test_arena_quick_fight(self):
        tab = MagicMock()
        # open_arena_tab: click + 4 polls (hidden) + visible
        # start_arena_fight: ensure_fight_tab + read_status + click attack
        calls = [
            _res("tab-arena"),  # click tab
            _res(json.dumps({"visible": False})),  # poll 1
            _res(json.dumps({"visible": False})),  # poll 2
            _res(json.dumps({"visible": False})),  # poll 3
            _res(json.dumps({"visible": False})),  # poll 4
            _res(json.dumps({"visible": True})),   # poll 5 (visible)
            _res(True),  # ensure_fight_tab
            _res(json.dumps({"ok": True, "has_charges": True, "elo": 1191})),  # read_status
            _res(True),  # click attack
        ]
        idx = 0
        async def mock_exec(js):
            nonlocal idx
            r = calls[idx]; idx += 1; return r
        tab.execute_script = AsyncMock(side_effect=mock_exec)
        
        with patch("baiaidle.arena.close_arena_modal", new_callable=AsyncMock) as mock_close:
            ok, msg = await arena_quick_fight(tab, buy_charges=True)
            self.assertTrue(ok)
            mock_close.assert_called_once_with(tab)


if __name__ == "__main__":
    unittest.main()
