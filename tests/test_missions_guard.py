import unittest
from unittest.mock import AsyncMock, patch

from baiaidle.codex import check_and_advance_codex_focus
from baiaidle.missions import (
    get_blocking_mission,
    set_active_guild_task,
    clear_active_guild_task,
    get_active_guild_task,
)
from baiaidle.settings import set_setting


def reset_state():
    clear_active_guild_task()
    set_setting("codex_focus_enabled", True)
    set_setting("codex_focus_attribute", "critDmg")
    set_setting("codex_focus_hunt", None)
    set_setting("bp_delivery_item", "")
    set_setting("bp_delivery_hunt", "")
    set_setting("bp_delivery_marked_no_sell", False)


class TestBlockingMission(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        reset_state()

    async def test_guild_task_in_progress_blocks_codex(self):
        """Task da Guilda em andamento prende a hunt: o Codex nao pode sobrescrever."""
        tab = AsyncMock()
        with patch("baiaidle.guild.get_tracked_task_progress", AsyncMock(return_value={
            "name": "Wereliones", "level": 250, "current": 30, "max": 120, "finished": False,
        })):
            mission = await get_blocking_mission(tab)

        self.assertIsNotNone(mission)
        self.assertEqual(mission["kind"], "guild_task")
        self.assertIn("Wereliones", mission["label"])
        # A registry foi reafirmada (sobrevive a reinicializacao do bot)
        self.assertEqual(get_active_guild_task()["name"], "Wereliones")

    async def test_finished_task_releases_the_hunt(self):
        """Task concluida no HUD limpa a registry e libera o Codex."""
        tab = AsyncMock()
        set_active_guild_task("Wereliones", "diaria", "Wereliones")
        with patch("baiaidle.guild.get_tracked_task_progress", AsyncMock(return_value={
            "name": "Wereliones", "level": 250, "current": 120, "max": 120, "finished": True,
        })):
            mission = await get_blocking_mission(tab)

        self.assertIsNone(mission)
        self.assertIsNone(get_active_guild_task())

    async def test_bp_delivery_blocks_codex(self):
        """Missao de ENTREGA do Passe prende a hunt definida pelo Onde farmar."""
        tab = AsyncMock()
        set_setting("bp_delivery_item", "Sacred Sword")
        set_setting("bp_delivery_hunt", "1337")

        with patch("baiaidle.guild.get_tracked_task_progress", AsyncMock(return_value=None)):
            mission = await get_blocking_mission(tab)

        self.assertIsNotNone(mission)
        self.assertEqual(mission["kind"], "bp_delivery")
        self.assertIn("Sacred Sword", mission["label"])
        self.assertEqual(mission["hunt"], "1337")

    async def test_kill_mission_does_not_block_codex(self):
        """Missoes de KILL do Passe contam em qualquer hunt e NAO bloqueiam o Codex."""
        tab = AsyncMock()
        with patch("baiaidle.guild.get_tracked_task_progress", AsyncMock(return_value=None)):
            mission = await get_blocking_mission(tab)

        self.assertIsNone(mission)

    async def test_delivery_beats_guild_task(self):
        """Entrega do Passe tem prioridade sobre a task da Guilda."""
        tab = AsyncMock()
        set_setting("bp_delivery_item", "Ultimate Weapon")
        set_setting("bp_delivery_hunt", "Necromante")
        set_active_guild_task("Omnitron Prime", "diaria", "Omnitron Prime")

        with patch("baiaidle.guild.get_tracked_task_progress", AsyncMock(return_value={
            "name": "Omnitron Prime", "level": 150, "current": 10, "max": 50, "finished": False,
        })):
            mission = await get_blocking_mission(tab)

        self.assertEqual(mission["kind"], "bp_delivery")
        self.assertEqual(mission["hunt"], "Necromante")

    async def test_saved_task_used_when_hud_is_unreadable(self):
        """HUD ilegivel usa a task persistida (evita que o Codex roube a caçada)."""
        tab = AsyncMock()
        set_active_guild_task("Glooth Bandit", "semanal", "Glooth Bandit")

        with patch("baiaidle.guild.get_tracked_task_progress", AsyncMock(return_value=None)):
            mission = await get_blocking_mission(tab)

        self.assertIsNotNone(mission)
        self.assertEqual(mission["kind"], "guild_task")
        self.assertEqual(mission["hunt"], "Glooth Bandit")


class TestCodexFocusRespectsMissions(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        reset_state()
        self.queue = [{
            "entry_name": "Dominio: Lion Knight I",
            "hunt_name": "Lion Knight",
            "bonus": "Dano Critico +1.0%",
            "pct_str": "35.0%",
            "pct_val": 35.0,
            "is_safe": True,
        }]

    async def test_codex_does_not_change_hunt_during_guild_task(self):
        """REGRESSAO: com Codex ligado e task ativa, a hunt NAO pode ser alterada."""
        set_setting("codex_focus_hunt", "Lion Knight")
        tab = AsyncMock()

        with patch("baiaidle.codex.get_party_average_level", AsyncMock(return_value=300)), \
             patch("baiaidle.codex.get_codex_attribute_queue", AsyncMock(return_value=self.queue)), \
             patch("baiaidle.codex.get_current_hunt", AsyncMock(return_value="Wereliones")), \
             patch("baiaidle.codex.change_hunt", AsyncMock(return_value=(True, "ok"))) as mock_change, \
             patch("baiaidle.guild.get_tracked_task_progress", AsyncMock(return_value={
                 "name": "Wereliones", "level": 250, "current": 30, "max": 120, "finished": False,
             })):

            res = await check_and_advance_codex_focus(tab, on_message=AsyncMock())

        mock_change.assert_not_called()
        self.assertTrue(res.get("blocked_by_mission"))
        # O Codex permanece pausado mas configurado para retomar depois
        self.assertTrue(res["enabled"])
        self.assertEqual(res["mission"]["hunt"], "Wereliones")

    async def test_codex_does_not_change_hunt_during_bp_delivery(self):
        set_setting("bp_delivery_item", "Sacred Sword")
        set_setting("bp_delivery_hunt", "1337")
        tab = AsyncMock()

        with patch("baiaidle.codex.get_party_average_level", AsyncMock(return_value=300)), \
             patch("baiaidle.codex.get_codex_attribute_queue", AsyncMock(return_value=self.queue)), \
             patch("baiaidle.codex.get_current_hunt", AsyncMock(return_value="1337")), \
             patch("baiaidle.codex.change_hunt", AsyncMock(return_value=(True, "ok"))) as mock_change, \
             patch("baiaidle.guild.get_tracked_task_progress", AsyncMock(return_value=None)):

            res = await check_and_advance_codex_focus(tab, on_message=AsyncMock())

        mock_change.assert_not_called()
        self.assertTrue(res.get("blocked_by_mission"))

    async def test_codex_advances_when_no_mission_active(self):
        """Sem missão ativa, o Codex retoma o redirecionamento normalmente."""
        tab = AsyncMock()

        with patch("baiaidle.codex.get_party_average_level", AsyncMock(return_value=300)), \
             patch("baiaidle.codex.get_codex_attribute_queue", AsyncMock(return_value=self.queue)), \
             patch("baiaidle.codex.get_current_hunt", AsyncMock(return_value="Infernal Demon")), \
             patch("baiaidle.guild.get_tracked_task_progress", AsyncMock(return_value=None)), \
             patch("baiaidle.codex.change_hunt", AsyncMock(return_value=(True, "ok"))) as mock_change:

            res = await check_and_advance_codex_focus(tab, on_message=AsyncMock())

        self.assertFalse(res.get("blocked_by_mission"))
        mock_change.assert_called_once()
        self.assertEqual(res["target"]["hunt_name"], "Lion Knight")

    async def test_respect_missions_false_forces_codex(self):
        """Uso manual (/codex) pode forcarm o Codex ignorando a guarda."""
        tab = AsyncMock()

        with patch("baiaidle.codex.get_party_average_level", AsyncMock(return_value=300)), \
             patch("baiaidle.codex.get_codex_attribute_queue", AsyncMock(return_value=self.queue)), \
             patch("baiaidle.codex.get_current_hunt", AsyncMock(return_value="Wereliones")), \
             patch("baiaidle.guild.get_tracked_task_progress", AsyncMock(return_value={
                 "name": "Wereliones", "level": 250, "current": 30, "max": 120, "finished": False,
             })), \
             patch("baiaidle.codex.change_hunt", AsyncMock(return_value=(True, "ok"))) as mock_change:

            res = await check_and_advance_codex_focus(tab, on_message=AsyncMock(), respect_missions=False)

        self.assertFalse(res.get("blocked_by_mission"))
        mock_change.assert_called_once()


class TestPriorityHuntResolution(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        reset_state()

    async def test_mission_wins_over_codex_focus(self):
        from baiaidle.sell import resolve_priority_hunt

        set_setting("codex_focus_hunt", "Lion Knight")
        tab = AsyncMock()

        with patch("baiaidle.guild.get_tracked_task_progress", AsyncMock(return_value={
            "name": "Dark Torturer", "level": 180, "current": 5, "max": 60, "finished": False,
        })):
            hunt = await resolve_priority_hunt(tab, None)

        self.assertEqual(hunt, "Dark Torturer")

    async def test_codex_used_when_no_mission(self):
        from baiaidle.sell import resolve_priority_hunt

        set_setting("codex_focus_hunt", "Lion Knight")
        tab = AsyncMock()

        with patch("baiaidle.guild.get_tracked_task_progress", AsyncMock(return_value=None)):
            hunt = await resolve_priority_hunt(tab, None)

        self.assertEqual(hunt, "Lion Knight")

    async def test_default_hunt_when_nothing_active(self):
        from baiaidle.sell import resolve_priority_hunt
        from baiaidle.sell import HuntStats

        set_setting("codex_focus_hunt", None)
        tab = AsyncMock()
        stats = HuntStats()
        stats.default_hunt = "Infernal Demon"

        with patch("baiaidle.guild.get_tracked_task_progress", AsyncMock(return_value=None)):
            hunt = await resolve_priority_hunt(tab, stats)

        self.assertEqual(hunt, "Infernal Demon")


if __name__ == "__main__":
    unittest.main()
