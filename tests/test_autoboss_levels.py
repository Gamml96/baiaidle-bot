import unittest

from baiaidle.autoboss_levels import (
    record_victory,
    record_defeat,
    resolve_target_level,
    get_saved_level,
    get_blocked_level,
    get_all_level_statuses,
    clear_boss_level,
    remember_boss_names,
    resolve_boss_name,
    SAFE_MARGIN,
)
from baiaidle.settings import set_setting


class TestAutoBossLevels(unittest.TestCase):

    def setUp(self):
        set_setting("autoboss_max_levels", {})
        set_setting("autoboss_blocked_levels", {})
        set_setting("autoboss_boss_names", {})

    def test_victory_records_max_level(self):
        record_victory("Infernal Demon", 345)
        self.assertEqual(get_saved_level("Infernal Demon"), 345)

    def test_victory_does_not_lower_max(self):
        record_victory("Infernal Demon", 345)
        record_victory("Infernal Demon", 300)
        self.assertEqual(get_saved_level("Infernal Demon"), 345)

    def test_defeat_blocks_level_with_margin(self):
        blocked = record_defeat("Infernal Demon", 350)
        self.assertEqual(blocked, 350 - SAFE_MARGIN)
        self.assertEqual(get_blocked_level("Infernal Demon"), 350 - SAFE_MARGIN)

    def test_victory_at_safe_level_keeps_block(self):
        blocked = 350 - SAFE_MARGIN
        record_victory("Infernal Demon", blocked)
        record_defeat("Infernal Demon", 350)
        # Vencer no nivel seguro NAO deve reabrir o maximo automaticamente
        record_victory("Infernal Demon", blocked)
        self.assertEqual(get_blocked_level("Infernal Demon"), blocked)
        self.assertEqual(resolve_target_level("Infernal Demon", "max"), blocked)

    def test_victory_above_block_clears_it(self):
        record_defeat("Infernal Demon", 350)  # bloqueia 349
        # Vitoria acima do bloqueio torna o bloqueio obsoleto
        record_victory("Infernal Demon", 360)
        self.assertIsNone(get_blocked_level("Infernal Demon"))

    def test_default_uses_saved_level(self):
        record_victory("Grim Reaper", 278)
        # Sem pedido explicito -> usa o nivel salvo
        self.assertEqual(resolve_target_level("Grim Reaper", None), 278)

    def test_default_no_history_returns_none(self):
        # Nunca lutou -> mantem padrao do jogo
        self.assertIsNone(resolve_target_level("Novo Boss", None))

    def test_explicit_max_respects_block(self):
        record_defeat("Infernal Demon", 350)
        blocked = get_blocked_level("Infernal Demon")
        # "max" foi configurado ANTES da morte -> respeita o limite salvo
        self.assertEqual(resolve_target_level("Infernal Demon", "max"), blocked)

    def test_clear_block_restores_max(self):
        record_defeat("Infernal Demon", 350)
        self.assertIsNotNone(get_blocked_level("Infernal Demon"))
        # Limpar o bloqueio (equivalente a re-selecionar "max" ou /bosslevels reset)
        clear_boss_level("Infernal Demon")
        self.assertIsNone(get_blocked_level("Infernal Demon"))
        self.assertEqual(resolve_target_level("Infernal Demon", "max"), "max")

    def test_max_without_block_returns_max(self):
        # Nunca morreu -> "max" retorna o max do jogo
        self.assertEqual(resolve_target_level("Infernal Demon", "max"), "max")

    def test_explicit_min_returned_as_is(self):
        self.assertEqual(resolve_target_level("Infernal Demon", "min"), "min")

    def test_numeric_string_treated_as_number(self):
        record_defeat("Infernal Demon", 350)
        # Preset pode entregar "100" como texto; deve ser tratado como int
        self.assertEqual(resolve_target_level("Infernal Demon", "100"), 100)

    def test_explicit_number_respects_block(self):
        record_defeat("Infernal Demon", 350)
        blocked = get_blocked_level("Infernal Demon")
        # Usuario tenta nivel acima do bloqueado -> e limitado
        result = resolve_target_level("Infernal Demon", 350)
        self.assertEqual(result, blocked)

    def test_explicit_number_below_block_allowed(self):
        record_defeat("Infernal Demon", 350)
        blocked = get_blocked_level("Infernal Demon")
        # Nivel abaixo do bloqueado e permitido
        self.assertEqual(resolve_target_level("Infernal Demon", 100), 100)

    def test_saved_level_respects_block(self):
        record_victory("Infernal Demon", 345)
        # Morreu num nivel mais baixo que o maximo salvo -> bloqueio conservador
        record_defeat("Infernal Demon", 340)
        blocked = get_blocked_level("Infernal Demon")
        # Nivel salvo (345) acima do bloqueado (339) -> retorna bloqueado
        result = resolve_target_level("Infernal Demon", None)
        self.assertEqual(result, blocked)

    def test_multiple_defeats_keep_most_conservative(self):
        record_defeat("Infernal Demon", 350)  # bloqueia 349
        record_defeat("Infernal Demon", 300)  # bloqueia 299
        self.assertEqual(get_blocked_level("Infernal Demon"), 300 - SAFE_MARGIN)

    def test_clear_removes_history(self):
        record_victory("Infernal Demon", 345)
        record_defeat("Grim Reaper", 280)
        clear_boss_level("Infernal Demon")
        self.assertIsNone(get_saved_level("Infernal Demon"))
        # Outro boss permanece intacto
        self.assertIsNotNone(get_blocked_level("Grim Reaper"))

    def test_remember_and_resolve_boss_name(self):
        from types import SimpleNamespace

        remember_boss_names([SimpleNamespace(index=1, name="Infernal Demon")])
        self.assertEqual(resolve_boss_name("1"), "Infernal Demon")
        self.assertEqual(resolve_boss_name("Infernal Demon"), "Infernal Demon")

    def test_unknown_index_kept_as_is(self):
        self.assertEqual(resolve_boss_name("99"), "99")

    def test_set_boss_difficulty_by_index_clears_block(self):
        from types import SimpleNamespace
        from baiaidle.autoboss_scheduler import set_boss_difficulty

        remember_boss_names([SimpleNamespace(index=1, name="Infernal Demon")])
        record_defeat("Infernal Demon", 350)
        self.assertIsNotNone(get_blocked_level("Infernal Demon"))

        # /setbossdiff 1 max -> libera o máximo do boss de índice 1
        set_boss_difficulty("1", "max")
        self.assertIsNone(get_blocked_level("Infernal Demon"))

    def test_get_all_level_statuses_includes_block_only(self):
        record_defeat("Grim Reaper", 280)
        statuses = get_all_level_statuses()
        self.assertIn("Grim Reaper", statuses)
        self.assertIsNone(statuses["Grim Reaper"]["saved"])
        self.assertEqual(statuses["Grim Reaper"]["blocked"], 280 - SAFE_MARGIN)


if __name__ == "__main__":
    unittest.main()
