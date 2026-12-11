import asyncio
import json
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from baiaidle.guild import open_guild_tasks, open_guild_activities, interact_with_guild_tasks


class TestGuildTasksOpen(unittest.IsolatedAsyncioTestCase):

    async def test_open_guild_activities_opens_modal_and_loads_tasks(self):
        """Testa o novo fluxo: abre Guild > Atividades > pílula diária > aguarda cards."""
        tab = MagicMock()

        # Nova sequência de chamadas:
        # 1. js_open -> modal não abre, clicou social
        # 2. click guild button
        # 3-5. polling modal width (3 tentativas, 3ª abre)
        # 6. click "Atividades" tab
        # 7. click "daily" pill
        # 8-9. check cards loaded (2ª vez ready)
        calls = [
            # 1. open guild
            {"result": {"result": {"value": json.dumps({"modal_open": False, "clicked": "social"})}}},
            # 2. click guild button
            {"result": {"result": {"value": True}}},
            # 3. poll modal width - not open yet
            {"result": {"result": {"value": json.dumps({"w": 0})}}},
            # 4. poll modal width - not open yet
            {"result": {"result": {"value": json.dumps({"w": 0})}}},
            # 5. poll modal width - OPEN
            {"result": {"result": {"value": json.dumps({"w": 800})}}},
            # 6. click Atividades tab
            {"result": {"result": {"value": True}}},
            # 7. click daily pill
            {"result": {"result": {"value": True}}},
            # 8. check loaded - not ready yet
            {"result": {"result": {"value": json.dumps({"ready": False, "secs": 0, "cards": 0})}}},
            # 9. check loaded - READY
            {"result": {"result": {"value": json.dumps({"ready": True, "secs": 1, "cards": 3})}}},
        ]

        call_idx = 0

        async def mock_execute(js):
            nonlocal call_idx
            if call_idx < len(calls):
                res = calls[call_idx]
                call_idx += 1
                return res
            return {"result": {"result": {"value": True}}}

        tab.execute_script = AsyncMock(side_effect=mock_execute)

        with patch("baiaidle.guild.ensure_hunt_menus_closed", new_callable=AsyncMock):
            success = await open_guild_activities(tab, "daily", timeout=5.0)
            self.assertTrue(success)
            # Verifica que foram feitas as chamadas esperadas
            self.assertEqual(call_idx, 9)

    async def test_open_guild_activities_modal_timeout(self):
        """Testa timeout quando modal não abre."""
        tab = MagicMock()

        # Modal nunca abre (w: 0 sempre)
        tab.execute_script = AsyncMock(return_value={
            "result": {"result": {"value": json.dumps({"w": 0})}}
        })

        with patch("baiaidle.guild.ensure_hunt_menus_closed", new_callable=AsyncMock):
            success = await open_guild_activities(tab, "daily", timeout=0.6)
            self.assertFalse(success)

    async def test_open_guild_activities_already_open(self):
        """Testa quando modal já está aberto."""
        tab = MagicMock()

        calls = [
            # 1. open guild -> já aberto
            {"result": {"result": {"value": json.dumps({"modal_open": True})}}},
            # 2. poll modal width - já aberto
            {"result": {"result": {"value": json.dumps({"w": 800})}}},
            # 3. click Atividades
            {"result": {"result": {"value": True}}},
            # 4. click daily pill
            {"result": {"result": {"value": True}}},
            # 5. check loaded - ready
            {"result": {"result": {"value": json.dumps({"ready": True, "secs": 1, "cards": 2})}}},
        ]

        call_idx = 0

        async def mock_execute(js):
            nonlocal call_idx
            if call_idx < len(calls):
                res = calls[call_idx]
                call_idx += 1
                return res
            return {"result": {"result": {"value": True}}}

        tab.execute_script = AsyncMock(side_effect=mock_execute)

        with patch("baiaidle.guild.ensure_hunt_menus_closed", new_callable=AsyncMock):
            success = await open_guild_activities(tab, "daily", timeout=2.0)
            self.assertTrue(success)
            self.assertEqual(call_idx, 5)

    async def test_open_guild_tasks_legacy_alias(self):
        """Verifica que open_guild_tasks ainda funciona como alias para daily."""
        tab = MagicMock()

        calls = [
            {"result": {"result": {"value": json.dumps({"modal_open": False, "clicked": "guild"})}}},
            {"result": {"result": {"value": True}}},
            {"result": {"result": {"value": json.dumps({"w": 800})}}},
            {"result": {"result": {"value": True}}},
            {"result": {"result": {"value": True}}},
            {"result": {"result": {"value": json.dumps({"ready": True, "secs": 1, "cards": 1})}}},
        ]

        call_idx = 0

        async def mock_execute(js):
            nonlocal call_idx
            if call_idx < len(calls):
                res = calls[call_idx]
                call_idx += 1
                return res
            return {"result": {"result": {"value": True}}}

        tab.execute_script = AsyncMock(side_effect=mock_execute)

        with patch("baiaidle.guild.ensure_hunt_menus_closed", new_callable=AsyncMock):
            success = await open_guild_tasks(tab, timeout=2.0)
            self.assertTrue(success)


if __name__ == "__main__":
    unittest.main()