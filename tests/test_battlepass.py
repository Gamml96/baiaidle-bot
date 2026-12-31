import json
import unittest
from unittest.mock import AsyncMock, patch, MagicMock

from baiaidle.battlepass import (
    get_battlepass_missions,
    process_battlepass,
)

class TestBattlepassLevels(unittest.IsolatedAsyncioTestCase):
    @patch("baiaidle.battlepass.open_battlepass", new_callable=AsyncMock)
    @patch("baiaidle.battlepass.close_battlepass", new_callable=AsyncMock)
    @patch("baiaidle.battlepass.deliver_battlepass_mission", new_callable=AsyncMock)
    async def test_process_battlepass_displays_missions(
        self,
        mock_deliver,
        mock_close,
        mock_open
    ):
        # Passe atual: sem escolha de dificuldade; process_battlepass coleta
        # recompensas/entregas e envia o resumo dos passes no Telegram.
        mock_open.return_value = True
        mock_close.return_value = True
        mock_deliver.return_value = (False, [])

        tab = MagicMock()
        fake_missions = [
            {
                "index": 0,
                "name": "Passe de Batalha",
                "level_text": "Nível 12",
                "description": "Kill 3/20",
                "has_claimable": False,
                "deliveries_ready": 0,
                "type": "pass_main",
            },
        ]
        tab.execute_script = AsyncMock(return_value={
            "result": {"result": {"value": json.dumps(fake_missions)}}
        })

        sent_messages = []

        async def fake_on_message(text, buttons=None):
            sent_messages.append(text)

        success, status = await process_battlepass(tab, on_message=fake_on_message)
        self.assertTrue(success)
        self.assertEqual(status, "finalizado")
        self.assertEqual(len(sent_messages), 1)
        self.assertIn("*Passe de Batalha* (Nível 12)", sent_messages[0])
        self.assertIn("Kill 3/20", sent_messages[0])

    async def test_get_battlepass_missions_parses_cards(self):
        tab = MagicMock()
        fake_missions = [
            {
                "index": 0,
                "name": "Passe de Batalha",
                "level_text": "Nível 12",
                "description": "Kill 3/20",
                "has_claimable": True,
                "deliveries_ready": 1,
                "type": "pass_main",
            }
        ]
        tab.execute_script = AsyncMock(return_value={
            "result": {"result": {"value": json.dumps(fake_missions)}}
        })

        missions = await get_battlepass_missions(tab)
        self.assertEqual(len(missions), 1)
        self.assertEqual(missions[0]["name"], "Passe de Batalha")
        self.assertEqual(missions[0]["level_text"], "Nível 12")
        self.assertTrue(missions[0]["has_claimable"])

    async def test_get_tracked_battlepass_progress_parses_hud(self):
        # HUD atual do passe: linhas .bpk-row com label + contagem; missões de
        # kill contam em qualquer caçada (sem hunt fixa nem troca de hunt).
        from baiaidle.battlepass import get_tracked_battlepass_progress
        tab = MagicMock()
        tab.execute_script = AsyncMock(return_value={
            "result": {"result": {"value": json.dumps({
                "label": "Kill 3/20",
                "count_text": "150/600",
                "tip": "Limpe 600 criaturas.",
                "is_ready": False,
            })}}
        })

        data = await get_tracked_battlepass_progress(tab)
        self.assertIsNotNone(data)
        self.assertEqual(data["hunt_name"], "Kill 3/20")
        self.assertIsNone(data["level"])
        self.assertEqual(data["current"], 150)
        self.assertEqual(data["max"], 600)
        self.assertFalse(data["finished"])
        self.assertFalse(data["requires_hunt_change"])

if __name__ == "__main__":
    unittest.main()
