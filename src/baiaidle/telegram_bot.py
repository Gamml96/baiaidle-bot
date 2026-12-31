import asyncio
import functools
from contextlib import asynccontextmanager
from pathlib import Path

# pyrefly: ignore [missing-import]
from telegram import (
    Update,
    BotCommand,
    BotCommandScopeDefault,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
)

# pyrefly: ignore [missing-import]
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    CallbackQueryHandler,
    MessageHandler,
    filters,
)
# pyrefly: ignore[missing-import]
from telegram.request import HTTPXRequest
# pyrefly: ignore[missing-import]
from telegram.error import RetryAfter, TimedOut, NetworkError

from baiaidle.autoboss import (
    AutoBoss,
    get_boss_list,
    format_boss_list,
    parse_boss_indices_and_difficulties,
)
from baiaidle.autoboss_scheduler import (
    load_autoboss_preset,
    set_preset_indices,
    set_preset_enabled,
    format_time_until_midnight,
    start_autoboss_scheduler,
    stop_autoboss_scheduler,
    get_boss_difficulty,
    set_boss_difficulty,
    set_default_boss_difficulty,
    clear_boss_difficulties,
    normalize_difficulty,
)
from baiaidle.autoboss_levels import (
    get_all_level_statuses,
    clear_boss_level,
    resolve_boss_name,
)
from baiaidle.bot import GameBot
from baiaidle.config import (
    TELEGRAM_ALLOWED_USER_ID,
    TELEGRAM_BOT_TOKEN,
)
from baiaidle.hunts import (
    get_current_hunt,
    get_current_hunt_with_tier,
    get_hunts_list,
    change_hunt,
    debug_hunts_dom,
    normalize_tier,
    TIER_LABELS,
)
from baiaidle.settings import get_setting, set_setting, load_settings
from baiaidle.guild import process_guild_tasks, accept_specific_task, get_tracked_task_progress, auto_select_best_guild_task
from baiaidle.battlepass import (
    process_battlepass,
    choose_battlepass_mission,
    get_tracked_battlepass_progress,
    auto_select_best_battlepass,
)
from baiaidle.codex import (
    process_codex_routine,
    get_codex_attribute_queue,
    check_and_advance_codex_focus,
    CODEX_ATTRIBUTES,
)
from baiaidle.daily import collect_daily_reward, cancel_daily_schedule
from baiaidle.expedition import (
    get_expedition_status,
    create_expedition_room,
    leave_expedition_lobby,
    list_expedition_characters,
    list_expedition_rooms,
    join_expedition_room,
    is_in_expedition_run,
    get_expedition_run_info,
)
from baiaidle.tree import get_tree_status, run_auto_tree
from baiaidle.ruinas import (
    open_ruinas_menu,
    close_ruinas_modal,
    read_ruinas_overview,
    read_ruinas_cards,
    read_ruinas_all,
    switch_ruinas_tier,
    set_ruinas_multiplier,
    enter_ruina,
    monitor_ruina_run,
    get_ruinas_reward,
    close_ruinas_reward,
    recommend_ruinas_card,
    record_ruinas_read,
    record_ruinas_run,
    load_ruinas_cache,
    normalize_ruinas_tier,
    ruinas_tier_label,
    format_pity_bar,
    parse_ruinas_callback,
)
from baiaidle.arena import (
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
from baiaidle.halloween import (
    get_halloween_status,
    enter_halloween_invasion,
    is_halloween_invasion_open,
)
from baiaidle.actions import (
    get_party_info,
    extract_member_level,
    get_party_average_level,
    get_loot_analyzer_coins,
    get_hud_data,
)
from baiaidle.sell import format_number, format_duration, is_training_location, DEFAULT_HUNT, resolve_priority_hunt
from baiaidle.missions import set_active_guild_task, get_blocking_mission



# ================================================================
# DECORATORS DE SEGURANÇA E ESTADO
# ================================================================

def authorized_only(func):
    """Garante que apenas o usuário autorizado no .env pode executar o comando."""
    @functools.wraps(func)
    async def wrapper(self, update: Update, context: ContextTypes.DEFAULT_TYPE, *args, **kwargs):
        if not self.authorized(update):
            await self.reject(update)
            return

        if update.effective_chat:
            self.chat_id = update.effective_chat.id

        return await func(self, update, context, *args, **kwargs)
    return wrapper


def require_bot_running(func):
    """Garante que o GameBot esteja ativo antes de processar comandos de jogo."""
    @functools.wraps(func)
    async def wrapper(self, update: Update, context: ContextTypes.DEFAULT_TYPE, *args, **kwargs):
        if not self.bot.is_running():
            if update.callback_query:
                await update.callback_query.answer("🔴 O bot está parado. Use /start primeiro.", show_alert=True)
            elif update.message:
                await update.message.reply_text("🔴 O bot está parado.\nUse /start primeiro.")
            return
        return await func(self, update, context, *args, **kwargs)
    return wrapper


# ================================================================
# CONTROLLER DO TELEGRAM
# ================================================================

class TelegramController:

    def __init__(self):
        self.bot = GameBot()
        self.auto_boss_instance = None
        self.application = None
        self.chat_id = TELEGRAM_ALLOWED_USER_ID
        self.action_lock = asyncio.Lock()
        self._last_expedition_rooms = []
        self._last_twitch_shop = {}
        self._tw_purchase_running = False
        self.natal_manager = None

        # Vincula o envio de mensagens do GameBot ao Telegram
        self.bot.on_message = self.send_hunt_msg
        self.bot.telegram_controller = self

        # Inicia o agendador de AutoBoss das 00h em segundo plano
        start_autoboss_scheduler(self)

    # ============================================================
    # AUTORIZAÇÃO E SEGURANÇA
    # ============================================================

    def authorized(self, update: Update) -> bool:
        # Fail-closed: sem TELEGRAM_ALLOWED_USER_ID no .env, NINGUÉM controla
        # o bot. (Antes era o contrário: sem o ID, qualquer pessoa que
        # encontrasse o bot tinha acesso total, inclusive /print e compras.)
        if TELEGRAM_ALLOWED_USER_ID is None:
            return False

        user = update.effective_user
        if not user:
            return False

        return user.id == TELEGRAM_ALLOWED_USER_ID

    async def reject(self, update: Update):
        if TELEGRAM_ALLOWED_USER_ID is None:
            # Modo bloqueado: ajuda o dono a se configurar sem liberar acesso.
            user = update.effective_user
            user_id = user.id if user else "?"
            msg = (
                "🔒 Bot bloqueado: TELEGRAM_ALLOWED_USER_ID não configurado.\n"
                f"Seu ID do Telegram é {user_id}. Defina "
                f"TELEGRAM_ALLOWED_USER_ID={user_id} no .env e reinicie o bot."
            )
            if update.callback_query:
                await update.callback_query.answer(msg, show_alert=True)
            elif update.message:
                await update.message.reply_text(msg)
            return

        if update.callback_query:
            await update.callback_query.answer("⛔ Acesso não autorizado.", show_alert=True)
        elif update.message:
            await update.message.reply_text("⛔ Você não tem autorização para controlar este bot.")

    # ============================================================
    # ENVIO SEGURO DE MENSAGENS (FALLBACK MARKDOWN)
    # ============================================================

    async def _send_safe_message(self, chat_id: int, text: str, reply_markup=None, parse_mode="Markdown"):
        """Envia mensagem tentando Markdown; se falhar na formatação, envia texto puro."""
        if not self.application:
            return None

        try:
            return await self.application.bot.send_message(
                chat_id=chat_id,
                text=text,
                parse_mode=parse_mode,
                reply_markup=reply_markup,
            )
        except Exception:
            # Fallback sem parse_mode para evitar perda de mensagens
            try:
                return await self.application.bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    reply_markup=reply_markup,
                )
            except Exception as err:
                print(f"Erro ao enviar mensagem para o Telegram: {err}")
                return None

    async def reply_safe(self, update: Update, text: str, reply_markup=None, parse_mode="Markdown"):
        """Responde a uma mensagem com fallback caso o parser de Markdown falhe."""
        if not update.message:
            return None

        try:
            return await update.message.reply_text(
                text=text,
                parse_mode=parse_mode,
                reply_markup=reply_markup,
            )
        except Exception:
            return await update.message.reply_text(
                text=text,
                reply_markup=reply_markup,
            )

    async def send_hunt_msg(self, text: str, buttons=None):
        """Callback invocado por rotinas assíncronas do bot para notificar no Telegram."""
        if not self.chat_id or not self.application:
            print(f"[Aviso] Telegram sem chat_id: {text}")
            return

        reply_markup = None
        if buttons:
            keyboard = [
                [InlineKeyboardButton(b["text"], callback_data=b["callback_data"])]
                for b in buttons
            ]
            reply_markup = InlineKeyboardMarkup(keyboard)

        await self._send_safe_message(self.chat_id, text, reply_markup=reply_markup)

    # ============================================================
    # ROTINAS AUXILIARES
    # ============================================================

    async def _reset_hunt_analyzer(self) -> bool:
        """Executa o reset do Hunt Analyzer no DOM do jogo e limpa estatísticas locais."""
        if not self.bot.tab:
            return False

        js_click_reset = "document.getElementById('hunt-reset')?.click();"
        js_click_confirm = "document.getElementById('confirm-yes')?.click();"

        await self.bot.tab.execute_script(js_click_reset)
        await asyncio.sleep(0.5)
        await self.bot.tab.execute_script(js_click_confirm)
        self.bot.hunt_stats.reset()

        # Reinicializa a contagem base das moedas no Loot Analyser
        try:
            current_coins = await get_loot_analyzer_coins(self.bot.tab)
            self.bot.hunt_stats.init_coins(current_coins)
        except Exception as e:
            print(f"Erro ao reinicializar moedas do Loot Analyser no reset: {e}")

        return True

    # ============================================================
    # MENU DE COMANDOS DO TELEGRAM
    # ============================================================

    async def setup_commands(self):
        commands = [
            BotCommand("menu", "🎛️ Painel Principal do Sistema"),
            BotCommand("status", "📊 Status do bot e da sessão"),
            BotCommand("start", "🟢 Iniciar o bot e abrir painel"),
            BotCommand("stop", "🔴 Parar o bot"),
            BotCommand("config", "⚙️ Painel de configurações rápidas"),
            BotCommand("settier", "📦 Definir tier mínimo para o baú"),
            BotCommand("setattrs", "💎 Definir atributos para o baú"),
            BotCommand("defaulthunt", "🧭 Definir hunt padrão pós-treino"),
            BotCommand("party", "👥 Ver status da equipe"),
            BotCommand("hunts", "🗺️ Listar hunts disponíveis"),
            BotCommand("hunt", "🏹 Mudar de hunt"),
            BotCommand("bosses", "⚔️ Listar bosses e cargas"),
            BotCommand("autoboss", "🚀 Iniciar AutoBoss"),
            BotCommand("stopautoboss", "⏹️ Parar AutoBoss"),
            BotCommand("setautoboss", "📋 Definir lista padrão de bosses"),
            BotCommand("setbossdiff", "🎯 Dificuldade dos bosses"),
            BotCommand("autoboss_on", "⏰ Ligar agendamento 00h"),
            BotCommand("autoboss_off", "🔕 Desligar agendamento 00h"),
            BotCommand("autoboss_status", "📊 Status do agendador AutoBoss"),
            BotCommand("bosslevels", "📈 Histórico de níveis dos bosses"),
            BotCommand("treino", "🧘‍♂️ Forçar ida para Treino Online"),
            BotCommand("casa", "🏠 Forçar ida para Dummie da Casa"),
            BotCommand("guildtask", "🎯 Gerenciar tasks da Guilda"),
            BotCommand("passe", "🎟️ Gerenciar missões do Passe"),
            BotCommand("halloween", "🎃 Gerenciar Invasão de Halloween"),
            BotCommand("automissoes", "⚙️ Missões automáticas pós-boss"),
            BotCommand("arvore", "🌳 Gerenciar Árvore de Habilidades"),
            BotCommand("codex", "📖 Gerenciar auto-completar do Codex"),
            BotCommand("daily", "🎁 Coletar recompensa diária"),
            BotCommand("expedicao", "🗺️ Salão e criação de salas de Expedição"),
            BotCommand("ruinas", "🏛️ Masmorras das Ruínas (garantia/pity e 1x-2x)"),
            BotCommand("arena", "⚔️ Arena PvP (elo, cargas e lutas)"),
            BotCommand("criarsala", "🚀 Criar sala de expedição (Go 10 / Nível Max)"),
            BotCommand("setexpchar", "👤 Definir personagem padrão da expedição"),
            BotCommand("print", "🖥️ Tirar print da tela do jogo"),
            BotCommand("recuperar", "🛠️ Fechar avisos e recuperar sessão"),
            BotCommand("reiniciar", "🔄 Recarregar e reiniciar a página do jogo"),
            BotCommand("debughunt", "🐞 Salvar HTML das hunts para depuração"),
            BotCommand("eventos", "🎉 Ver eventos ativos"),
            BotCommand("overlays", "🧩 Ver overlays ativos"),
            BotCommand("twitch", "📺 Twitch Streaming Coin"),
            BotCommand("reset", "🧹 Zerar estatísticas e Analyzer"),
            BotCommand("help", "❓ Mostrar lista de ajuda"),
            BotCommand("ajuda", "❓ Mostrar lista de ajuda"),
        ]

        try:
            await self.application.bot.set_my_commands(commands, scope=BotCommandScopeDefault())
            print("Menu de comandos do Telegram configurado com sucesso.")
        except Exception as e:
            print(f"[Aviso] Não foi possível atualizar a lista de comandos no Telegram: {e}")

    # ============================================================
    # CALLBACK: AUTOBOSS CONCLUÍDO
    # ============================================================

    async def autoboss_finished(self):
        print("\n========================================")
        print("AutoBoss terminou.")
        print("========================================\n")

        if self.bot:
            self.bot.auto_boss_instance = None
            if hasattr(self.bot, "touch_activity"):
                self.bot.touch_activity()

        auto_missions = get_setting("auto_missions_after_boss", True)
        if auto_missions and self.bot.is_running():
            if self.auto_boss_instance:
                await self.auto_boss_instance.send_message("⚔️ *AutoBoss concluído!*\nIniciando sequência de missões automáticas (Passe & Guild)...")
            self.auto_boss_instance = None

            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    await self.run_auto_missions()
                except Exception as e:
                    print(f"Erro ao executar auto missões pós-boss: {e}")
                finally:
                    if hasattr(self.bot, "hunt_stats"):
                        self.bot.hunt_stats.is_in_training = False
                        self.bot.hunt_stats.training_type = ""
                        self.bot.hunt_stats.force_sell = True
                    if hasattr(self.bot, "touch_activity"):
                        self.bot.touch_activity()
                    self.bot.resume_hunt()
        else:
            if hasattr(self.bot, "hunt_stats"):
                self.bot.hunt_stats.is_in_training = False
                self.bot.hunt_stats.training_type = ""
                self.bot.hunt_stats.force_sell = True

            if hasattr(self.bot, "touch_activity"):
                self.bot.touch_activity()
            self.bot.resume_hunt()

            if self.auto_boss_instance:
                await self.auto_boss_instance.send_message("🏹 Hunt retomada automaticamente.")
            self.auto_boss_instance = None

    async def _report_codex_result(self, res: dict, reply, *, label: str = "Alvo"):
        """
        Apresenta o resultado de check_and_advance_codex_focus.
        Quando o Codex foi suspenso por uma missão ativa, explica o motivo em vez
        de ficar silencioso (res.get("target") vem ausente nesse caso).
        """
        if not res:
            return
        if res.get("blocked_by_mission"):
            mission = res.get("mission") or {}
            await reply(
                "⏸️ *Foco do Codex suspenso temporariamente.*\n"
                f"🎯 {mission.get('label', 'Missão ativa')} prendeu a caçada.\n"
                "🔁 O Codex retoma sozinho assim que a missão for concluída/entregue.",
                parse_mode="Markdown",
            )
            return
        if res.get("target"):
            t = res["target"]
            lvl = f" · Lv. {t['hunt_level']}" if t.get("hunt_level") else ""
            await reply(
                f"📍 *{label}:* `{t['hunt_name']}` ({t['pct_str']} concluído{lvl})\n"
                f"🎁 Recompensa: {t['bonus']}",
                parse_mode="Markdown",
            )

    async def run_auto_missions(self, on_message=None):
        """
        Executa a cadeia autônoma de missões:
        1. Calcula a média dos níveis dos personagens da party.
        2. Tenta selecionar a melhor missão do Passe de Batalha (Difícil -> Média -> Fácil).
        3. Se o Passe já estiver finalizado ou concluído, tenta a melhor Task da Guilda (Semanais -> Diárias).
        4. Sempre notifica o resultado detalhado no Telegram para que o usuário saiba o que aconteceu.
        """
        send_fn = on_message or self.bot.on_message
        if not self.bot or not self.bot.tab:
            if send_fn:
                await send_fn("⚠️ Bot ou aba do jogo não estão disponíveis no momento.")
            return

        if hasattr(self.bot, "touch_activity"):
            self.bot.touch_activity()

        avg_lvl = await get_party_average_level(self.bot.tab)

        bp_desc = "Não verificado"
        guild_desc = "Não verificado"
        started_new_hunt = False

        # 1. TENTA O PASSE DE BATALHA
        bp_tracked = await get_tracked_battlepass_progress(self.bot.tab)
        if bp_tracked and not bp_tracked.get("finished") and bp_tracked.get("requires_hunt_change"):
            bp_desc = f"Já em andamento ({bp_tracked['hunt_name']})"
            await change_hunt(self.bot.tab, bp_tracked["hunt_name"])
            started_new_hunt = True
        else:
            try:
                success, status = await auto_select_best_battlepass(self.bot.tab, avg_lvl, on_message=send_fn)
                if success and status == "recuperada":
                    bp_desc = "Missão em andamento retomada"
                    started_new_hunt = True
                elif success and status not in ["finalizado", "nenhuma_compativel"]:
                    bp_desc = f"Iniciada ({status})"
                    started_new_hunt = True
                elif status == "finalizado":
                    bp_desc = "Nenhuma missão disponível (já concluídas hoje ou bloqueadas)"
                elif status == "nenhuma_compativel":
                    bp_desc = f"Nenhuma missão compatível com o nível médio ({avg_lvl})"
                else:
                    bp_desc = str(status)
            except Exception as e:
                bp_desc = f"Erro: {e}"

        # 2. SE O PASSE NÃO INICIOU UMA NOVA HUNT (JÁ CONCLUÍDO OU INCOMPATÍVEL), AVALIA A GUILDA
        if not started_new_hunt:
            task_tracked = await get_tracked_task_progress(self.bot.tab)
            if task_tracked and not task_tracked.get("finished"):
                guild_desc = f"Já em andamento ({task_tracked['name']})"
                set_active_guild_task(task_tracked["name"], None, task_tracked["name"])
                await change_hunt(self.bot.tab, task_tracked["name"])
                started_new_hunt = True
            else:
                try:
                    success, status = await auto_select_best_guild_task(self.bot.tab, avg_lvl, on_message=send_fn)
                    if success and status == "recuperada":
                        guild_desc = "Task em andamento retomada"
                        started_new_hunt = True
                    elif success and status not in ["finalizado", "nenhuma_compativel"]:
                        guild_desc = f"Iniciada ({status})"
                        started_new_hunt = True
                    elif status == "finalizado":
                        guild_desc = "Nenhuma task disponível (todas concluídas ou limite atingido)"
                    elif status == "nenhuma_compativel":
                        guild_desc = f"Nenhuma task compatível com o nível médio ({avg_lvl})"
                    else:
                        guild_desc = str(status)
                except Exception as e:
                    guild_desc = f"Erro: {e}"

        # Se nenhuma missão nova foi iniciada (todas feitas ou incompatíveis), retorna
        # para a hunt pela hierarquia completa: missão ativa > Codex > last_hunt > padrão.
        if not started_new_hunt:
            fallback_target = await resolve_priority_hunt(self.bot.tab, getattr(self.bot, "hunt_stats", None))
            await change_hunt(self.bot.tab, fallback_target)
            if send_fn:
                summary = (
                    "ℹ️ *Verificação de Auto Missões Finalizada*\n\n"
                    f"• 🎟️ *Passe de Batalha:* {bp_desc}\n"
                    f"• 🛡️ *Tasks da Guilda:* {guild_desc}\n"
                    f"📊 *Nível médio da Party:* `{avg_lvl}`\n\n"
                    f"🏹 Retornando caçada para: *{fallback_target}*"
                )
                await send_fn(summary)

    # ============================================================
    # HANDLERS: START & STOP
    # ============================================================

    @authorized_only
    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if self.bot.is_running():
            await update.message.reply_text(
                "🟢 O bot já está rodando.",
                reply_markup=self.get_persistent_reply_keyboard(),
            )
            await self.show_main_menu(update, context)
            return

        await update.message.reply_text(
            "⏳ Iniciando bot...\n"
            "Aguarde o login e a validação."
        )

        self.chat_id = update.effective_chat.id

        try:
            success, message = await self.bot.start()
            if success:
                await update.message.reply_text(
                    f"🟢 {message}",
                    reply_markup=self.get_persistent_reply_keyboard(),
                )
                await self.show_main_menu(update, context)
                # Inicia rotina da Daily de forma segura (com lock e pausa de hunt)
                asyncio.create_task(self._start_daily_routine())
            else:
                await update.message.reply_text(f"⚠️ {message}")
        except Exception as e:
            await update.message.reply_text(f"❌ Erro ao iniciar bot:\n{e}")

    async def _start_daily_routine(self):
        """Verificação inicial da Daily com segurança (lock e pausa de hunt)."""
        await asyncio.sleep(2)
        if not self.bot.is_running():
            return
        async with self.action_lock:
            self.bot.pause_hunt()
            try:
                await collect_daily_reward(
                    self.bot.tab,
                    self.bot.on_message,
                    bot=self.bot,
                    action_lock=self.action_lock,
                )
            except Exception as e:
                print(f"Erro na verificação inicial da Daily: {e}")
            finally:
                self.bot.resume_hunt()

    @authorized_only
    async def stop(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        cancel_daily_schedule()

        if not self.bot.is_running():
            await update.message.reply_text("🔴 O bot já está parado.")
            return

        if self.auto_boss_instance:
            await self.auto_boss_instance.stop()
            self.auto_boss_instance = None
            if self.bot:
                self.bot.auto_boss_instance = None
                if hasattr(self.bot, "touch_activity"):
                    self.bot.touch_activity()

        await update.message.reply_text("⏳ Parando bot...")

        try:
            await self.bot.stop()
            await update.message.reply_text("🔴 Bot parado.\nTelegram continua online.")
        except Exception as e:
            await update.message.reply_text(f"❌ Erro ao parar bot:\n{e}")

    # ============================================================
    # RESUMO DE EXPERIÊNCIA DA EQUIPE
    # ============================================================

    def _format_party_xp_summary(self, party_data: list) -> str:
        """
        Formata o resumo de experiência da Party (Lvl inicial, Lvl atual e XP).
        """
        if not party_data:
            return ""

        role_emojis = {
            "TANK": "🛡️",
            "SUP": "🪄",
            "DPS": "⚔️",
        }

        lines = ["👥 *EXPERIÊNCIA DA EQUIPE*"]

        for member in party_data:
            role = member.get("role", "Membro")
            role_emoji = role_emojis.get(role, "👤")
            name = member.get("name", "Desconhecido")
            xp = member.get("xp_pct", "")
            if xp and not xp.endswith("%"):
                xp = f"{xp}%"
            if not xp:
                xp = "0%"

            curr_lvl = extract_member_level(member)

            # Busca level inicial registrado
            init_lvl = self.bot.initial_party_levels.get(name)
            if init_lvl is None and role:
                init_lvl = self.bot.initial_party_levels.get(f"role_{role}")

            # Se não havia sido registrado no start, registra agora como fallback
            if init_lvl is None and curr_lvl is not None:
                init_lvl = curr_lvl
                self.bot.initial_party_levels[name] = curr_lvl
                if role:
                    self.bot.initial_party_levels[f"role_{role}"] = curr_lvl

            lines.append("")
            lines.append(f"{role_emoji} *{role}* - {name}")

            if init_lvl is not None and curr_lvl is not None:
                diff = curr_lvl - init_lvl
                diff_str = f"+{diff}" if diff >= 0 else f"{diff}"
                lines.append(f"⭐ Lvl Inicial: {init_lvl} | Atual: {curr_lvl} ({diff_str}) | 🌟 XP: {xp}")
            elif curr_lvl is not None:
                lines.append(f"⭐ Lvl Atual: {curr_lvl} | 🌟 XP: {xp}")
            else:
                lines.append(f"🌟 XP: {xp}")

        return "\n".join(lines)

    # ============================================================
    # HANDLER: /STATUS
    # ============================================================

    @authorized_only
    async def status(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self.bot.is_running():
            await update.message.reply_text("🔴 BOT OFFLINE\n\nUse /start para iniciar.")
            return

        # Resumo de experiência dos personagens
        party_summary = ""
        if self.bot.tab:
            try:
                party_data = await get_party_info(self.bot.tab)
                if party_data:
                    party_summary = self._format_party_xp_summary(party_data)
            except Exception as e:
                print(f"Erro ao obter party no status: {e}")

        if self.auto_boss_instance and self.auto_boss_instance.state.running:
            state = self.auto_boss_instance.state
            queue = state.queue
            position = state.current_position + 1

            lines = [
                "🟢 BOT ONLINE",
                "",
                "Atividade: ⚔️ AUTOBOSS",
                "",
                f"Boss atual: {state.current_boss}",
                f"Índice: {state.current_index}",
                "",
                f"Progresso: {position}/{len(queue)}",
                "",
                "Fila:",
            ]

            for i, index in enumerate(queue):
                if i < state.current_position:
                    marker = "✅"
                elif i == state.current_position:
                    marker = "▶️"
                else:
                    marker = "⏳"
                lines.append(f"{marker} {index}")

            if party_summary:
                lines.append("")
                lines.append(party_summary)

            await self.reply_safe(update, "\n".join(lines), reply_markup=self.get_quick_action_keyboard(), parse_mode="Markdown")
            return

        current_hunt = "Desconhecida"
        if self.bot.tab:
            try:
                current_hunt = await get_current_hunt_with_tier(self.bot.tab)
            except Exception:
                current_hunt = "Desconhecida"

        is_in_exp = False
        exp_info = {}
        if self.bot.tab:
            try:
                exp_info = await get_expedition_run_info(self.bot.tab)
                is_in_exp = bool(exp_info.get("in_expedition"))
            except Exception:
                pass

        is_train, train_type = is_training_location(current_hunt)
        if getattr(self.bot.hunt_stats, "is_in_expedition", False) or is_in_exp:
            phase = exp_info.get("phase_text") or "Em andamento"
            activity_str = f"⚔️ EXPEDIÇÃO ({phase})"
        elif getattr(self.bot.hunt_stats, "is_in_training", False) or is_train:
            activity_str = "🏠 CASA (DUMMIES)" if train_type == "casa" else "🧘‍♂️ TREINO ONLINE"
        else:
            activity_str = "🏹 HUNT"

        lines = [
            "🟢 BOT ONLINE",
            "",
            f"Atividade: {activity_str}",
            f"Local atual: {current_hunt}",
            "",
            "AutoBoss: inativo.",
        ]

        if self.bot.hunt_stats.sales > 0 or self.bot.hunt_stats.total_gold > 0:
            lines.extend([
                "",
                f"💰 Acumulado da Hunt: {format_number(self.bot.hunt_stats.total_gold)} gold ({self.bot.hunt_stats.sales} vendas)",
                f"⏱️ Duração: {format_duration(self.bot.hunt_stats.elapsed())} | ⚖️ Gold/h: {format_number(int(self.bot.hunt_stats.gold_per_hour()))}",
            ])
            if self.bot.hunt_stats.total_coin_gold > 0:
                parts = []
                if self.bot.hunt_stats.session_crystal_coins > 0:
                    parts.append(f"{format_number(self.bot.hunt_stats.session_crystal_coins)} crystal")
                if self.bot.hunt_stats.session_platinum_coins > 0:
                    parts.append(f"{format_number(self.bot.hunt_stats.session_platinum_coins)} plat")
                if self.bot.hunt_stats.session_gold_coins > 0:
                    parts.append(f"{format_number(self.bot.hunt_stats.session_gold_coins)} gold")
                coins_str = ", ".join(parts)
                lines.append(f"🪙 Moedas na Sessão: +{format_number(self.bot.hunt_stats.total_coin_gold)} gold ({coins_str})")


        if party_summary:
            lines.append("")
            lines.append(party_summary)

        await self.reply_safe(update, "\n".join(lines), reply_markup=self.get_quick_action_keyboard(), parse_mode="Markdown")

    # ============================================================
    # HANDLER: /PARTY
    # ============================================================

    async def _reply_party_details(self, target_message):
        """Helper para escanear e exibir os dados da party."""
        try:
            party_data = await get_party_info(self.bot.tab)
            if not party_data:
                await target_message.reply_text("❌ Nenhum membro da Party encontrado.")
                return

            role_emojis = {
                "TANK": "🛡️",
                "SUP": "🪄",
                "DPS": "⚔️",
            }

            msg = "👥 *SUA PARTY*\n\n"
            for member in party_data:
                role = member.get("role", "Membro")
                role_emoji = role_emojis.get(role, "👤")
                name = member.get("name", "Desconhecido")
                meta = member.get("meta", "")
                hp = member.get("hp", "")
                mana = member.get("mana", "")
                xp = member.get("xp_pct", "")

                msg += f"{role_emoji} *{role}* - {name} ({meta})\n"
                msg += f"❤️ HP: {hp} | 💧 Mana: {mana}\n"

                if member.get("magic_shield"):
                    msg += f"💠 M. Shield: {member['magic_shield']}\n"

                msg += f"🌟 XP: {xp}\n\n"

            await self._send_safe_message(self.chat_id, msg.strip(), parse_mode="Markdown")
        except Exception as e:
            await target_message.reply_text(f"❌ Erro ao ler Party: {e}")

    @authorized_only
    @require_bot_running
    async def party(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await update.message.reply_text("⏳ Escaneando a equipe...")
        await self._reply_party_details(update.message)

    # ============================================================
    # HANDLERS: HUNTS
    # ============================================================

    @authorized_only
    @require_bot_running
    async def hunts(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if self.action_lock.locked():
            await update.message.reply_text("⏳ Há outra ação em andamento no jogo. Aguarde um instante.")
            return

        arg_tier = None
        if context.args:
            raw_t = context.args[0].strip().lower()
            if raw_t in ("normal", "nightmare", "nm", "hell", "hl"):
                arg_tier = normalize_tier(raw_t)

        await update.message.reply_text("⏳ Capturando lista atual de Hunts disponíveis (Normal, Nightmare e Hell)...")

        async with self.action_lock:
            self.bot.pause_hunt()
            try:
                current = await get_current_hunt_with_tier(self.bot.tab)
                hunts_data = await get_hunts_list(self.bot.tab, force_refresh=True)

                if not hunts_data:
                    await update.message.reply_text("❌ Nenhuma hunt encontrada ou ocorreu falha ao abrir o menu.")
                elif arg_tier:
                    await self._send_hunts_tier_list(update, hunts_data, current, arg_tier, page=0)
                else:
                    await self._send_hunts_tier_menu(update, hunts_data, current)
            except Exception as e:
                await update.message.reply_text(f"❌ Erro ao listar hunts: {e}")
            finally:
                self.bot.resume_hunt()

    @authorized_only
    @require_bot_running
    async def hunt(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not context.args:
            await update.message.reply_text(
                "Uso: `/hunt <numero>` ou `/hunt <nome> [normal|nightmare|hell]`\n"
                "Exemplo: `/hunt Kongra nightmare` ou `/hunt Catacomb hell`",
                parse_mode="Markdown",
            )
            return

        if self.auto_boss_instance and self.auto_boss_instance.state.running:
            await update.message.reply_text("⚠️ O AutoBoss está em execução. Aguarde finalizar ou use /stopautoboss.")
            return

        if self.action_lock.locked():
            await update.message.reply_text("⏳ Há outra ação em andamento no jogo. Aguarde um instante.")
            return

        hunt_identifier = " ".join(context.args)
        await update.message.reply_text(f"⏳ Alterando destino de caça para: {hunt_identifier}...")

        async with self.action_lock:
            self.bot.pause_hunt()
            try:
                success, msg = await change_hunt(self.bot.tab, hunt_identifier)
                if success:
                    await self._reset_hunt_analyzer()
                    if hasattr(self.bot, "hunt_stats"):
                        self.bot.hunt_stats.is_in_training = False
                        self.bot.hunt_stats.training_type = ""
                        self.bot.hunt_stats.force_sell = True
                        self.bot.hunt_stats.force_action = None
                        self.bot.hunt_stats.manual_hunt_override = True
                    await update.message.reply_text(
                        f"✅ {msg}\n🔄 Estatísticas e Analyzer resetados!\n⚡ Venda automática retomada."
                    )
                else:
                    await update.message.reply_text(f"❌ {msg}")
            except Exception as e:
                await update.message.reply_text(f"❌ Erro ao mudar de hunt: {e}")
            finally:
                self.bot.resume_hunt()

    @authorized_only
    @require_bot_running
    async def debughunt(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if self.action_lock.locked():
            await update.message.reply_text("⏳ Há outra ação em andamento no jogo. Aguarde um instante.")
            return

        await update.message.reply_text("⏳ Capturando código HTML do modal de Hunts para diagnóstico...")

        async with self.action_lock:
            self.bot.pause_hunt()
            try:
                dom = await debug_hunts_dom(self.bot.tab)
                if dom:
                    with open("hunts_dom.txt", "w", encoding="utf-8") as f:
                        f.write(dom)
                    await update.message.reply_text(
                        "DOM capturado! Salvo na máquina como 'hunts_dom.txt'. Primeiros 4000 caracteres:"
                    )
                    await update.message.reply_text(dom[:4000])
                else:
                    await update.message.reply_text("❌ Falha ao capturar.")
            except Exception as e:
                await update.message.reply_text(f"❌ Erro: {e}")
            finally:
                self.bot.resume_hunt()

    # ============================================================
    # HANDLERS: BOSSES & AUTOBOSS
    # ============================================================

    @authorized_only
    @require_bot_running
    async def bosses(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if self.action_lock.locked():
            await update.message.reply_text("⏳ Há outra ação em andamento no jogo. Aguarde um instante.")
            return

        await update.message.reply_text("⏳ Capturando lista atual de bosses e cargas...")

        async with self.action_lock:
            try:
                charges, bosses = await get_boss_list(self.bot.tab)
                text = format_boss_list(charges, bosses)
                text += "\n\nUse:\n`/autoboss 1,2,3`"
                await self.reply_safe(update, text, parse_mode="Markdown")
            except Exception as e:
                await update.message.reply_text(f"❌ Erro ao obter bosses:\n{e}")

    @authorized_only
    @require_bot_running
    async def autoboss(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if self.auto_boss_instance and self.auto_boss_instance.state.running:
            await update.message.reply_text(
                "⚠️ Já existe um AutoBoss em execução.\n\nUse /stopautoboss primeiro."
            )
            return

        if not context.args:
            preset = load_autoboss_preset()
            indices = preset.get("boss_indices", [])
            preset_diffs = preset.get("boss_difficulties", {})
            if indices:
                indices_str = ", ".join(map(str, indices))
                diff_info = ""
                if preset_diffs:
                    diff_items = [f"{k}:{v}" for k, v in preset_diffs.items()]
                    diff_info = f"\n🎯 *Dificuldades:* {', '.join(diff_items)}"
                await self.reply_safe(
                    update,
                    f"🚀 *Iniciando AutoBoss na lista predefinida:* `[{indices_str}]`...{diff_info}",
                    parse_mode="Markdown"
                )
            else:
                await update.message.reply_text(
                    "ℹ️ *Nenhuma lista predefinida configurada.*\n\n"
                    "Uso:\n"
                    "• `/autoboss 1,2,3` - Inicia com a lista informada\n"
                    "• `/autoboss 1:4, 2:max, 3` - Inicia com dificuldades customizadas\n"
                    "• `/setautoboss 1,2,3` - Define a lista predefinida permanente\n"
                    "• `/setbossdiff` - Configura dificuldades por boss",
                    parse_mode="Markdown"
                )
                return
            diffs_to_use = preset_diffs
        else:
            argument = " ".join(context.args)
            try:
                indices, inline_diffs = parse_boss_indices_and_difficulties(argument)
            except ValueError as e:
                await update.message.reply_text(f"❌ {e}")
                return
            preset = load_autoboss_preset()
            diffs_to_use = dict(preset.get("boss_difficulties", {}))
            diffs_to_use.update(inline_diffs)

        self.auto_boss_instance = AutoBoss(self.bot.tab, bot=self.bot, difficulties=diffs_to_use)
        if self.bot:
            self.bot.auto_boss_instance = self.auto_boss_instance
            if hasattr(self.bot, "touch_activity"):
                self.bot.touch_activity()

        async def send_message(text):
            await self.send_hunt_msg(text)

        self.auto_boss_instance.on_message = send_message
        self.auto_boss_instance.on_finished = self.autoboss_finished

        self.bot.pause_hunt()

        try:
            success, message = await self.auto_boss_instance.start(indices)
            if not success:
                if self.bot:
                    self.bot.auto_boss_instance = None
                self.bot.resume_hunt()
                self.auto_boss_instance = None
                await update.message.reply_text(f"❌ {message}")
                return

            await update.message.reply_text(f"{message}\n\n🏹 Hunt pausada.")
        except Exception as e:
            if self.bot:
                self.bot.auto_boss_instance = None
            self.bot.resume_hunt()
            self.auto_boss_instance = None
            await update.message.reply_text(f"❌ Erro ao iniciar AutoBoss:\n{e}")

    def _format_boss_level_history(self) -> str:
        """Formata o histórico de níveis máximos conquistados por boss."""
        statuses = get_all_level_statuses()
        if not statuses:
            return "_Sem histórico de níveis ainda. O bot salva automaticamente ao vencer um boss._"

        lines = ["📊 *Histórico de Níveis por Boss:*"]
        for boss_name, status in statuses.items():
            parts = []
            if status.get("saved") is not None:
                parts.append(f"🏆 máx {status['saved']}")
            if status.get("blocked") is not None:
                parts.append(f"🔒 limite {status['blocked']}")
            lines.append(f"• `{boss_name}`: " + " · ".join(parts))

        lines.append(
            "\n🛡️ Ao morrer, o bot bloqueia o nível recuando 1 nível "
            "(ex: morreu no 350 → limite 349) para não repetir a morte.\n"
            "O bloqueio continua ativo mesmo após vencer no nível seguro, para "
            "o bot não tentar o máximo e morrer de novo.\n"
            "Para liberar o máximo novamente, re-selecione `max` para o boss "
            "(`/setbossdiff <boss> max`) ou use `/bosslevels reset`."
        )
        return "\n".join(lines)

    @authorized_only
    async def setautoboss(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not context.args:
            preset = load_autoboss_preset()
            indices = preset.get("boss_indices", [])
            enabled = preset.get("enabled", False)
            status_emoji = "🟢 Ativado" if enabled else "🔴 Desativado"
            indices_str = ", ".join(map(str, indices)) if indices else "Nenhum configurado"
            diffs = preset.get("boss_difficulties", {})
            default_diff = preset.get("default_difficulty")
            def_str = f"`{default_diff}`" if default_diff is not None else "_Padrão do jogo_"
            diffs_str = ", ".join([f"{k}:{v}" for k, v in diffs.items()]) if diffs else "_Nenhuma (usa padrão)_"

            await self.reply_safe(
                update,
                f"📋 *Configuração da Lista Predefinida do AutoBoss*\n\n"
                f"• Bosses predefinidos: `[{indices_str}]`\n"
                f"• Agendamento das 00h: {status_emoji}\n"
                f"• Dificuldade padrão: {def_str}\n"
                f"• Dificuldades por boss: {diffs_str}\n\n"
                f"Para alterar a lista de bosses:\n`/setautoboss 1,2,3` ou `/setautoboss 1:4, 2:max, 3`\n\n"
                f"Para gerenciar dificuldades:\n`/setbossdiff`\n\n"
                f"{self._format_boss_level_history()}",
                parse_mode="Markdown"
            )
            return

        argument = " ".join(context.args)
        try:
            indices, inline_diffs = parse_boss_indices_and_difficulties(argument)
            preset = set_preset_indices(indices)
            if inline_diffs:
                for k, v in inline_diffs.items():
                    set_boss_difficulty(k, v)
                preset = load_autoboss_preset()

            indices_str = ", ".join(map(str, indices))
            enabled = preset.get("enabled", False)
            status_text = "🟢 Ativado (rodará às 00h)" if enabled else "🔴 Desativado (use /autoboss_on para ativar às 00h)"
            diff_msg = ""
            if inline_diffs:
                diff_items_str = ", ".join([f"{k}:{v}" for k, v in inline_diffs.items()])
                diff_msg = f"\n🎯 Dificuldades configuradas: `[{diff_items_str}]`"

            await self.reply_safe(
                update,
                f"✅ *Lista Predefinida de AutoBoss Atualizada!*\n\n"
                f"📋 Bosses configurados: `[{indices_str}]`{diff_msg}\n"
                f"⏰ Agendamento das 00h: {status_text}\n\n"
                f"Você pode iniciar essa lista a qualquer momento usando `/autoboss`.",
                parse_mode="Markdown"
            )
        except ValueError as e:
            await update.message.reply_text(
                f"❌ {e}\nExemplo de uso: `/setautoboss 1,2,3` ou `/setautoboss 1:4, 2:max, 3`",
                parse_mode="Markdown"
            )

    @authorized_only
    async def setbossdiff(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Configura a dificuldade de um boss específico ou padrão."""
        if not context.args:
            preset = load_autoboss_preset()
            diffs = preset.get("boss_difficulties", {})
            default_diff = preset.get("default_difficulty")
            def_str = f"`{default_diff}`" if default_diff is not None else "_Padrão do jogo (a que vier)_"

            diffs_lines = []
            if diffs:
                for k, v in diffs.items():
                    diffs_lines.append(f"• Boss `{k}`: `{v}`")
                diffs_str = "\n".join(diffs_lines)
            else:
                diffs_str = "_Nenhuma regra específica configurada (usam o padrão)._"

            msg = (
                "🎯 *CONFIGURAÇÃO DE DIFICULDADE DO AUTOBOSS*\n\n"
                f"• Dificuldade padrão: {def_str}\n\n"
                f"📋 *Dificuldades por Boss:*\n{diffs_str}\n\n"
                "💡 *Como configurar:*\n"
                "• `/setbossdiff 1 4` - Define dificuldade 4 para o boss índice 1\n"
                "• `/setbossdiff Mimar Haffar 4` - Define dificuldade 4 por nome\n"
                "• `/setbossdiff 1 max` - Maior dificuldade liberada\n"
                "• `/setbossdiff 1 min` - Menor dificuldade\n"
                "• `/setbossdiff 1 padrao` - Reseta boss para usar o padrão\n"
                "• `/setbossdiff padrao 3` - Define padrão global (ex: 3)\n"
                "• `/setbossdiff padrao reset` - Reseta padrão global para o jogo\n"
                "• `/setbossdiff limpar` - Limpa todas as regras personalizadas\n\n"
                "_Dica:_ você também pode definir direto na lista: `/autoboss 1:4, 2:max, 3`"
            )
            await self.reply_safe(update, msg, parse_mode="Markdown")
            return

        # /setbossdiff limpar
        if len(context.args) == 1 and context.args[0].lower() in ("limpar", "clear"):
            clear_boss_difficulties()
            await self.reply_safe(
                update,
                "🧹 *Todas as dificuldades personalizadas foram limpas!*\n"
                "O bot utilizará a dificuldade que vier por padrão no jogo para todos os bosses.",
                parse_mode="Markdown"
            )
            return

        # /setbossdiff padrao <valor>
        if len(context.args) == 2 and context.args[0].lower() in ("padrao", "padrão", "default"):
            val = context.args[1].lower()
            norm = normalize_difficulty(val)
            set_default_boss_difficulty(norm)
            if norm is None:
                await self.reply_safe(
                    update,
                    "✅ *Dificuldade padrão resetada!*\nO bot usará a que vier por padrão no jogo para bosses sem regra específica.",
                    parse_mode="Markdown"
                )
            else:
                await self.reply_safe(
                    update,
                    f"✅ *Dificuldade padrão definida para:* `{norm}`\nBosses sem regra específica usarão esta dificuldade.",
                    parse_mode="Markdown"
                )
            return

        # /setbossdiff <boss_key> <dificuldade>
        if len(context.args) >= 2:
            val = context.args[-1].lower()
            boss_key = " ".join(context.args[:-1]).strip()
            norm = normalize_difficulty(val)
            set_boss_difficulty(boss_key, norm)
            if norm is None:
                await self.reply_safe(
                    update,
                    f"✅ Dificuldade personalizada para *{boss_key}* foi removida (usará a padrão).",
                    parse_mode="Markdown"
                )
            else:
                await self.reply_safe(
                    update,
                    f"✅ *Dificuldade para '{boss_key}' definida para:* `{norm}`",
                    parse_mode="Markdown"
                )
            return

        await self.reply_safe(
            update,
            "❌ Formato inválido. Use:\n`/setbossdiff <boss/índice> <dificuldade>`\nExemplo: `/setbossdiff 1 4` ou `/setbossdiff Mimar Haffar 4`",
            parse_mode="Markdown"
        )

    @authorized_only
    async def autoboss_on(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        preset = set_preset_enabled(True)
        indices = preset.get("boss_indices", [])
        indices_str = ", ".join(map(str, indices)) if indices else "Nenhum (configure com /setautoboss)"
        time_left = format_time_until_midnight()

        msg = (
            f"🟢 *AutoBoss Noturno Ativado com Sucesso!*\n\n"
            f"O bot executará automaticamente às 00:00 (Horário de Brasília - reset diário de cargas).\n"
            f"📋 *Lista Predefinida:* `[{indices_str}]`\n"
            f"⏳ *Próximo reset em:* {time_left}\n\n"
        )
        if not indices:
            msg += "⚠️ *Atenção:* Você ainda não definiu a lista de bosses. Use `/setautoboss 1,2,3` para configurar."
        else:
            msg += "Use `/autoboss_off` caso queira desativar o agendamento."

        await self.reply_safe(update, msg, parse_mode="Markdown")

    @authorized_only
    async def autoboss_off(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        set_preset_enabled(False)
        await self.reply_safe(
            update,
            "🔴 *AutoBoss Noturno Desativado.*\n\n"
            "O agendamento automático das 00h (Horário de Brasília) foi desligado.\n"
            "Você ainda pode iniciar o AutoBoss manualmente a qualquer momento com `/autoboss`.",
            parse_mode="Markdown"
        )

    @authorized_only
    async def autoboss_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        preset = load_autoboss_preset()
        indices = preset.get("boss_indices", [])
        indices_str = ", ".join(map(str, indices)) if indices else "Nenhum"
        enabled = preset.get("enabled", False)
        status_sched = "🟢 Ativado (rodará às 00h)" if enabled else "🔴 Desativado"
        time_left = format_time_until_midnight()

        diffs = preset.get("boss_difficulties", {})
        default_diff = preset.get("default_difficulty")
        if diffs:
            diff_items = [f"{k}:{v}" for k, v in list(diffs.items())[:5]]
            if len(diffs) > 5:
                diff_items.append(f"+{len(diffs) - 5} mais")
            diffs_summary = ", ".join(diff_items)
        elif default_diff is not None:
            diffs_summary = f"Padrão: {default_diff}"
        else:
            diffs_summary = "Padrão do jogo"

        is_running = self.auto_boss_instance and self.auto_boss_instance.state.running
        status_current = "⚔️ Em combate" if is_running else "💤 Parado"

        text = (
            f"📊 *PAINEL AUTOBOSS*\n\n"
            f"• Estado atual: {status_current}\n"
            f"• Agendamento (00h): {status_sched}\n"
            f"• Lista predefinida: `[{indices_str}]`\n"
            f"• Dificuldades: `{diffs_summary}`\n"
            f"• Próximo reset das cargas em: {time_left} (00:00 Horário de Brasília)\n"
        )

        if self.bot.is_running() and not self.action_lock.locked():
            try:
                charges, _ = await get_boss_list(self.bot.tab)
                text += f"• Cargas disponíveis: *{charges}*\n"
            except Exception:
                pass

        text += (
            f"\nComandos úteis:\n"
            f"• `/autoboss` - Executa a lista predefinida\n"
            f"• `/setautoboss 1,2,3` - Altera a lista predefinida\n"
            f"• `/setbossdiff` - Configura dificuldades por boss\n"
            f"• `/autoboss_on` - Ativa agendamento das 00h\n"
            f"• `/autoboss_off` - Desativa agendamento das 00h\n"
            f"• `/stopautoboss` - Interrompe AutoBoss em andamento"
        )
        await self.reply_safe(update, text, parse_mode="Markdown")

    @authorized_only
    async def bosslevels(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Exibe ou limpa o histórico de níveis máximos e bloqueios do AutoBoss."""
        args = context.args or []
        if args and args[0].lower() in ["reset", "limpar", "clear"]:
            if len(args) > 1:
                raw_target = " ".join(args[1:])
                target = resolve_boss_name(raw_target)
                clear_boss_level(target)
                await update.message.reply_text(f"✅ Histórico de nível do boss `{target}` foi limpo/resetado.")
            else:
                # Limpa tudo se não especificar o boss
                from baiaidle.settings import set_setting
                set_setting("autoboss_max_levels", {})
                set_setting("autoboss_blocked_levels", {})
                await update.message.reply_text("✅ Histórico completo de níveis do AutoBoss foi limpo/resetado.")
            return

        statuses = get_all_level_statuses()
        if not statuses:
            await update.message.reply_text(
                "📊 *Histórico de Níveis do AutoBoss*\n\n"
                "_Nenhum nível máximo registrado ainda._\n"
                "O bot registra automaticamente conforme vence ou perde lutas contra os bosses.\n\n"
                "Para limpar tudo: `/bosslevels reset`",
                parse_mode="Markdown"
            )
            return

        lines = ["📊 *Histórico de Níveis do AutoBoss*\n"]
        for boss_name, status in statuses.items():
            parts = []
            if status.get("saved") is not None:
                parts.append(f"🏆 Máx *{status['saved']}*")
            if status.get("blocked") is not None:
                parts.append(f"🔒 Limite atual: *{status['blocked']}*")
            if not parts:
                parts.append("_sem dados_")
            lines.append(f"• *{boss_name}*: " + " · ".join(parts))

        lines.append(
            "\n💡 *Comandos:* \n"
            "• `/bosslevels reset` - Limpa todo o histórico\n"
            "• `/bosslevels reset <Nome do Boss>` - Reseta um boss específico"
        )
        await self.reply_safe(update, "\n".join(lines), parse_mode="Markdown")

    @authorized_only
    @require_bot_running
    async def stopautoboss(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self.auto_boss_instance:
            await update.message.reply_text("⚠️ Nenhum AutoBoss está ativo.")
            return

        if not self.auto_boss_instance.state.running:
            self.auto_boss_instance = None
            if self.bot:
                self.bot.auto_boss_instance = None
            self.bot.resume_hunt()
            await update.message.reply_text("⚠️ Nenhum AutoBoss está ativo.\n🏹 Hunt retomada.")
            return

        await update.message.reply_text("⏳ Parando AutoBoss...")

        try:
            stopped = await self.auto_boss_instance.stop()
            self.auto_boss_instance = None
            if self.bot:
                self.bot.auto_boss_instance = None
                if hasattr(self.bot, "touch_activity"):
                    self.bot.touch_activity()
            if hasattr(self.bot, "hunt_stats"):
                self.bot.hunt_stats.is_in_training = False
                self.bot.hunt_stats.training_type = ""
                self.bot.hunt_stats.force_sell = True
            self.bot.resume_hunt()

            if stopped:
                await update.message.reply_text("🛑 AutoBoss parado.\n\n🏹 Hunt retomada.")
            else:
                await update.message.reply_text("⚠️ AutoBoss já estava parado.\n\n🏹 Hunt retomada.")
        except Exception as e:
            if self.bot:
                self.bot.auto_boss_instance = None
            if hasattr(self.bot, "hunt_stats"):
                self.bot.hunt_stats.is_in_training = False
                self.bot.hunt_stats.training_type = ""
                self.bot.hunt_stats.force_sell = True
            self.bot.resume_hunt()
            await update.message.reply_text(f"❌ Erro ao parar AutoBoss:\n{e}")

    # ============================================================
    # HANDLERS: REGENERAÇÃO DE STAMINA (TREINO / CASA)
    # ============================================================

    @authorized_only
    @require_bot_running
    async def treino(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        self.bot.hunt_stats.force_action = "treino"
        await update.message.reply_text(
            "⏳ Comando recebido!\nO bot interromperá as vendas para ir ao Treino Online instantaneamente."
        )

    @authorized_only
    @require_bot_running
    async def casa(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        self.bot.hunt_stats.force_action = "casa"
        await update.message.reply_text(
            "⏳ Comando recebido!\nO bot interromperá as vendas para ir à Casa instantaneamente."
        )

    # ============================================================
    # HANDLERS: GUILD TASKS & BOTÕES INLINE
    # ============================================================

    @authorized_only
    @require_bot_running
    async def guildtask(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if self.auto_boss_instance and self.auto_boss_instance.state.running:
            await update.message.reply_text("⚠️ O AutoBoss está em execução. Aguarde finalizar ou use /stopautoboss.")
            return

        if self.action_lock.locked():
            await update.message.reply_text("⏳ Há outra ação em andamento no jogo. Aguarde um instante.")
            return

        await update.message.reply_text("⏳ Processando tasks da Guilda...")

        async with self.action_lock:
            self.bot.pause_hunt()
            try:
                success, msg = await process_guild_tasks(self.bot.tab, self.bot.on_message)

                if msg == "aguardando_escolha":
                    pass
                elif msg in ["limite_atingido", "nenhuma_nova"]:
                    await update.message.reply_text("✅ Nenhuma task nova disponível na Guilda.")
                elif success and msg == "recuperada":
                    pass
                elif success:
                    await update.message.reply_text(f"✅ {msg}")
                else:
                    await update.message.reply_text(f"⚠️ Aviso: {msg}")
            except Exception as e:
                await update.message.reply_text(f"❌ Erro ao processar task da guild: {e}")
            finally:
                self.bot.resume_hunt()

    @authorized_only
    @require_bot_running
    async def task(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not context.args:
            await update.message.reply_text(
                "⚠️ Uso incorreto.\n"
                "Digite: `/task facil`, `/task media` ou `/task dificil`\n"
                "Ou especifique: `/task diaria facil` ou `/task semanal media`",
                parse_mode="Markdown"
            )
            return

        args = [a.lower().replace("á", "a").replace("é", "e").replace("í", "i") for a in context.args]
        dificuldade = None
        categoria = None
        for a in args:
            if a in ["facil", "media", "dificil"]:
                dificuldade = a
            elif a in ["diaria", "diarias"]:
                categoria = "diaria"
            elif a in ["semanal", "semanais"]:
                categoria = "semanal"

        if not dificuldade:
            await update.message.reply_text(
                "⚠️ Dificuldade inválida.\n"
                "Opções: `facil`, `media` ou `dificil`\n"
                "Exemplos: `/task facil`, `/task semanal facil`",
                parse_mode="Markdown"
            )
            return

        if self.auto_boss_instance and self.auto_boss_instance.state.running:
            await update.message.reply_text("⚠️ O AutoBoss está em execução. Aguarde finalizar ou use /stopautoboss.")
            return

        if self.action_lock.locked():
            await update.message.reply_text("⏳ Há outra ação em andamento no jogo. Aguarde um instante.")
            return

        cat_desc = f" ({categoria.capitalize()})" if categoria else ""
        await update.message.reply_text(f"⏳ Buscando task{cat_desc} ({dificuldade})...")

        async with self.action_lock:
            self.bot.pause_hunt()
            try:
                success, msg = await accept_specific_task(self.bot.tab, dificuldade, category=categoria, on_message=self.bot.on_message)
                if success:
                    await update.message.reply_text(f"✅ {msg}")
                else:
                    await update.message.reply_text(f"⚠️ {msg}")
            except Exception as e:
                await update.message.reply_text(f"❌ Erro ao aceitar task: {e}")
            finally:
                self.bot.resume_hunt()

    @authorized_only
    @require_bot_running
    async def passe(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if context.args:
            return await self.passetask(update, context)

        if self.auto_boss_instance and self.auto_boss_instance.state.running:
            await update.message.reply_text("⚠️ O AutoBoss está em execução. Aguarde finalizar ou use /stopautoboss.")
            return

        if self.action_lock.locked():
            await update.message.reply_text("⏳ Há outra ação em andamento no jogo. Aguarde um instante.")
            return

        await update.message.reply_text("⏳ Processando missões do Passe de Batalha...")

        async with self.action_lock:
            self.bot.pause_hunt()
            try:
                hunt_de_inicio = await get_current_hunt_with_tier(self.bot.tab)
                success, msg = await process_battlepass(self.bot.tab, self.bot.on_message)

                if msg in ["finalizado", "nenhuma_nova", "aguardando_escolha"]:
                    if msg != "aguardando_escolha":
                        await change_hunt(self.bot.tab, hunt_de_inicio)
                        if hasattr(self.bot, "hunt_stats"):
                            self.bot.hunt_stats.is_in_training = False
                            self.bot.hunt_stats.training_type = ""
                            self.bot.hunt_stats.force_sell = True
                        await update.message.reply_text(f"✅ Missões do Passe finalizadas!\nRetornando para a hunt: {hunt_de_inicio}\n⚡ Venda automática retomada.")
                elif success and msg == "recuperada":
                    pass
                elif success:
                    if hasattr(self.bot, "hunt_stats"):
                        self.bot.hunt_stats.is_in_training = False
                        self.bot.hunt_stats.training_type = ""
                        self.bot.hunt_stats.force_sell = True
                    await update.message.reply_text(f"✅ {msg}\n⚡ Venda automática retomada.")
                else:
                    await update.message.reply_text(f"⚠️ Aviso: {msg}")
            except Exception as e:
                await update.message.reply_text(f"❌ Erro ao processar passe: {e}")
            finally:
                self.bot.resume_hunt()

    @authorized_only
    @require_bot_running
    async def passetask(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not context.args:
            await update.message.reply_text(
                "⚠️ Uso incorreto.\nDigite: /passetask facil, /passetask media ou /passetask dificil\n(Ou: /passe <dificuldade>)"
            )
            return

        dificuldade = context.args[0].lower().replace("á", "a").replace("é", "e").replace("í", "i")
        if dificuldade not in ["facil", "media", "dificil"]:
            await update.message.reply_text("⚠️ Dificuldade inválida.\nOpções: facil, media ou dificil")
            return

        if self.auto_boss_instance and self.auto_boss_instance.state.running:
            await update.message.reply_text("⚠️ O AutoBoss está em execução. Aguarde finalizar ou use /stopautoboss.")
            return

        if self.action_lock.locked():
            await update.message.reply_text("⏳ Há outra ação em andamento no jogo. Aguarde um instante.")
            return

        await update.message.reply_text(f"⏳ Buscando missão do Passe ({dificuldade})...")

        async with self.action_lock:
            self.bot.pause_hunt()
            try:
                success, msg = await choose_battlepass_mission(self.bot.tab, dificuldade, on_message=self.bot.on_message)
                if success:
                    if hasattr(self.bot, "hunt_stats"):
                        self.bot.hunt_stats.is_in_training = False
                        self.bot.hunt_stats.training_type = ""
                        self.bot.hunt_stats.force_sell = True
                    await update.message.reply_text(f"✅ {msg}\n⚡ Venda automática retomada.")
                else:
                    await update.message.reply_text(f"⚠️ {msg}")
            except Exception as e:
                await update.message.reply_text(f"❌ Erro ao aceitar missão do Passe: {e}")
            finally:
                self.bot.resume_hunt()

    @authorized_only
    async def automissoes(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if context.args:
            arg = context.args[0].lower()
            if arg in ["on", "1", "true", "ativar", "ligar"]:
                set_setting("auto_missions_after_boss", True)
            elif arg in ["off", "0", "false", "desativar", "desligar"]:
                set_setting("auto_missions_after_boss", False)
            elif arg in ["run", "agora", "iniciar", "start"]:
                if self.action_lock.locked():
                    await update.message.reply_text("⏳ Há outra ação em andamento no jogo. Aguarde um instante.")
                    return
                await update.message.reply_text("⏳ Verificando missões do Passe e Tasks da Guilda...")
                async with self.action_lock:
                    self.bot.pause_hunt()
                    try:
                        await self.run_auto_missions(on_message=self.bot.on_message)
                    except Exception as e:
                        await update.message.reply_text(f"❌ Erro ao executar auto missões: {e}")
                    finally:
                        self.bot.resume_hunt()
                return

        current = get_setting("auto_missions_after_boss", True)
        st = "🟢 Ativado" if current else "🔴 Desativado"
        await update.message.reply_text(
            f"⚙️ *Auto Missões Pós-Boss:* {st}\n\n"
            f"Quando ativado, ao finalizar o AutoBoss o bot verifica automaticamente:\n"
            f"1. Passe de Batalha (entregas prontas e missões de kill)\n"
            f"2. Tasks da Guilda (Semanais ➔ Diárias, Difícil ➔ Média ➔ Fácil)\n"
            f"Comparando com a média de level da party.\n\n"
            f"_As missões de kill do Passe contam em qualquer caçada. Já as missões de_ "
            f"_ENTREGA definem uma hunt específica pelo \"Onde farmar\" da Cyclopedia,_ "
            f"_e essa hunt tem prioridade sobre o Auto Codex._\n\n"
            f"Comandos:\n"
            f"• `/automissoes on` - Ativa execução automática pós-boss\n"
            f"• `/automissoes off` - Desativa execução automática\n"
            f"• `/automissoes run` - Executa a verificação e início agora",
            parse_mode="Markdown"
        )

    @authorized_only
    @require_bot_running
    async def halloween(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if context.args:
            arg = context.args[0].lower()
            if arg in ["on", "1", "true", "ativar", "ligar"]:
                set_setting("auto_halloween_invasion", True)
                await update.message.reply_text("🟢 Auto Invasão de Halloween *Ativada*!\nO bot entrará automaticamente nas janelas das 01:30, 04:30, 07:30, 10:30, 13:30, 16:30, 19:30 e 22:30.", parse_mode="Markdown")
                return
            elif arg in ["off", "0", "false", "desativar", "desligar"]:
                set_setting("auto_halloween_invasion", False)
                await update.message.reply_text("🔴 Auto Invasão de Halloween *Desativada*.", parse_mode="Markdown")
                return
            elif arg in ["run", "entrar", "start", "iniciar"]:
                if self.action_lock.locked():
                    await update.message.reply_text("⏳ Há outra ação em andamento no jogo. Aguarde um instante.")
                    return
                await update.message.reply_text("⏳ Verificando e entrando na Invasão de Halloween...")
                async with self.action_lock:
                    self.bot.pause_hunt()
                    try:
                        success, msg = await enter_halloween_invasion(self.bot.tab, on_message=self.bot.on_message)
                        if success:
                            await update.message.reply_text(f"✅ {msg}")
                        else:
                            await update.message.reply_text(f"⚠️ {msg}")
                    except Exception as e:
                        await update.message.reply_text(f"❌ Erro ao entrar na invasão: {e}")
                    finally:
                        self.bot.resume_hunt()
                return

        hw = await get_halloween_status(self.bot.tab) if self.bot.tab else {}
        auto_hw = get_setting("auto_halloween_invasion", True)
        st_icon = "🟢 Ativado" if auto_hw else "🔴 Desativado"
        if hw.get("is_dungeon"):
            open_str = "⚔️ *Na Caverna da Invasão*"
        elif hw.get("quota_done"):
            q_txt = hw.get("quota_text", "100/100")
            open_str = f"✅ *Cota {q_txt} cumprida!* (Aguardando próxima)"
        elif hw.get("can_enter"):
            closes = hw.get("closes_in")
            c_str = f" (Fecha em {closes})" if closes else ""
            open_str = f"🔥 *ABERTA AGORA!*{c_str}"
        else:
            open_str = f"Fechada (Próxima: *{hw.get('next_time', 'N/D')}*)"

        meta_str = hw.get("goal", "N/D")
        quota_disp = hw.get("quota_text", "0/100") if hw.get("quota_text") else "0/100"

        await update.message.reply_text(
            f"🎃 *EVENTO • NIGHT OF THE HOLLOW PUMPKIN*\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🚪 *Status da Invasão:* {open_str}\n"
            f"🎯 *Sua Cota na Janela:* `{quota_disp}`\n"
            f"📊 *Meta do Servidor:* `{meta_str}`\n"
            f"⚙️ *Auto Invasão:* {st_icon}\n"
            f"⏰ *Janelas:* `01:30 · 04:30 · 07:30 · 10:30 · 13:30 · 16:30 · 19:30 · 22:30`\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Comandos:\n"
            f"• `/halloween on` - Ativa entrada automática nas janelas\n"
            f"• `/halloween off` - Desativa entrada automática\n"
            f"• `/halloween entrar` - Força tentativa de entrada agora",
            parse_mode="Markdown"
        )

    @authorized_only
    @require_bot_running
    async def arvore(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if context.args:
            arg = context.args[0].lower()
            if arg in ["on", "1", "true", "ativar", "ligar"]:
                set_setting("auto_tree_enabled", True)
                await update.message.reply_text(
                    "✅ *Auto Árvore de Habilidades ATIVADA!*\n"
                    "O bot distribuirá pontos pendentes automaticamente seguindo a prioridade:\n"
                    "• *MS*: Dano Mágico & Crítico ➔ Avatar of Storm\n"
                    "• *Eir (ED)*: Cura & Dano Mágico ➔ Avatar of Nature\n"
                    "• *Tyr (EK)*: Defesa, Armadura & HP ➔ Avatar of Steel\n"
                    "• *RP*: Dano à Distância & Sagrado ➔ Avatar of Light\n"
                    "• *EM (Monk)*: Dano Físico (punho) & Crítico ➔ Avatar of Balance",
                    parse_mode="Markdown"
                )
                return
            elif arg in ["off", "0", "false", "desativar", "desligar"]:
                set_setting("auto_tree_enabled", False)
                await update.message.reply_text("🛑 *Auto Árvore de Habilidades DESATIVADA!*", parse_mode="Markdown")
                return
            elif arg in ["run", "agora", "iniciar", "start", "alocar"]:
                if self.action_lock.locked():
                    await update.message.reply_text("⏳ Há outra ação em andamento no jogo. Aguarde um instante.")
                    return
                await update.message.reply_text("⏳ Verificando e alocando pontos da Árvore de Habilidades...")
                async with self.action_lock:
                    self.bot.pause_hunt()
                    try:
                        res = await run_auto_tree(self.bot.tab, force=True)
                        if res.get("allocated_total", 0) > 0:
                            lines = []
                            for d in res.get("details", []):
                                lines.append(f"• *{d['title']}*: +{d['spent']} pts ➔ {', '.join(d['nodes'])}")
                            msg = "🌳 *Árvore de Habilidades Atualizada com Sucesso!*\n\n" + "\n".join(lines)
                            await update.message.reply_text(msg, parse_mode="Markdown")
                        else:
                            await update.message.reply_text("ℹ️ Nenhum personagem possuía pontos disponíveis para alocar no momento.")
                    except Exception as e:
                        await update.message.reply_text(f"❌ Erro ao alocar pontos da árvore: {e}")
                    finally:
                        self.bot.resume_hunt()
                return

        # Sem argumentos: consulta status atual e exibe painel interativo
        if self.action_lock.locked():
            await update.message.reply_text("⏳ Há outra ação em andamento no jogo. Aguarde um instante.")
            return

        await update.message.reply_text("⏳ Consultando status da Árvore de Habilidades...")
        async with self.action_lock:
            self.bot.pause_hunt()
            try:
                status_list = await get_tree_status(self.bot.tab)
            except Exception as e:
                status_list = []
                await update.message.reply_text(f"❌ Erro ao consultar status da árvore: {e}")
            finally:
                self.bot.resume_hunt()

        auto_on = get_setting("auto_tree_enabled", True)
        st_icon = "🟢 Ativado" if auto_on else "🔴 Desativado"
        lines = [
            "🌳 *SISTEMA • ÁRVORE DE HABILIDADES*",
            "━━━━━━━━━━━━━━━━━━━━━━━━━━",
            f"⚙️ *Alocação Automática:* {st_icon}",
            "",
            "👥 *Status dos Personagens:*",
        ]
        has_pending = False
        if status_list:
            for s in status_list:
                pts = s.get("points", 0)
                spent = s.get("spent", 0)
                title = s.get("title", f"Personagem {s.get('index')}")
                if pts > 0:
                    has_pending = True
                    lines.append(f"• *{title}*: `{pts} pts disponíveis` (Gastos: {spent}) ⚠️")
                else:
                    lines.append(f"• *{title}*: `0 pts disponíveis` (Gastos: {spent}) ✅")
        else:
            lines.append("⚠️ Não foi possível ler as informações da árvore.")

        lines.extend([
            "",
            "🎯 *Prioridades Configuradas:*",
            "• *Royal MS*: Dano Mágico & Crítico ➔ Avatar of Storm (T11)",
            "• *Royal Eir*: Cura & Dano Mágico ➔ Avatar of Nature (T11)",
            "• *Royal Tyr*: Defesa, Armadura & HP ➔ Avatar of Steel (T11)",
            "• *Royal Paladin (RP)*: Dano Físico/Sagrado & Double Shot ➔ Avatar of Light (T11)",
            "• *Royal Monk (EM)*: Dano Físico (punho), Crítico & Double Shot ➔ Avatar of Balance (T11)",
            "",
            "Comandos:",
            "• `/arvore on` - Ativa alocação automática periódica",
            "• `/arvore off` - Desativa alocação automática",
            "• `/arvore run` - Força alocação imediata de pontos",
        ])

        keyboard = [
            [
                InlineKeyboardButton("🚀 Alocar Pontos Agora", callback_data="btn_arvore_run"),
                InlineKeyboardButton("⚙️ " + ("Desativar" if auto_on else "Ativar"), callback_data="btn_arvore_toggle"),
            ],
            [
                InlineKeyboardButton("🔄 Atualizar Status", callback_data="btn_arvore_status"),
                InlineKeyboardButton("🔙 Menu Principal", callback_data="btn_menu"),
            ],
        ]

        await update.message.reply_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    @authorized_only
    @require_bot_running
    async def codex(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Comando /codex [on|off|foco <attr>|fila|entregar]"""
        args = context.args or []
        if not args:
            await self.show_codex_menu(update, context)
            return

        cmd = args[0].lower()
        if cmd == "on":
            set_setting("codex_focus_enabled", True)
            attr = get_setting("codex_focus_attribute", "critDmg")
            attr_label = CODEX_ATTRIBUTES.get(attr, attr)
            await update.message.reply_text(
                f"🟢 *Modo Foco no Codex Ativado!*\n"
                f"🎯 Atributo: *{attr_label}*\n"
                f"🔍 Buscando a hunt mais próxima de completar...",
                parse_mode="Markdown"
            )
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    res = await check_and_advance_codex_focus(self.bot.tab, on_message=self.bot.on_message)
                    await self._report_codex_result(res, update.message.reply_text, label="Alvo Definido")
                except Exception as e:
                    await update.message.reply_text(f"❌ Erro ao alinhar alvo do Codex: {e}")
                finally:
                    self.bot.resume_hunt()

        elif cmd == "off":
            set_setting("codex_focus_enabled", False)
            set_setting("codex_focus_hunt", None)
            await update.message.reply_text("🔴 *Modo Foco no Codex Desativado.*", parse_mode="Markdown")

        elif cmd in ["foco", "set", "atributo"]:
            if len(args) < 2:
                attrs_list = "\n".join([f"• `{k}`: {v}" for k, v in CODEX_ATTRIBUTES.items()])
                await update.message.reply_text(
                    f"⚠️ Especifique o atributo desejado.\n\n*Atributos disponíveis:*\n{attrs_list}\n\nExemplo: `/codex foco critDmg`",
                    parse_mode="Markdown"
                )
                return
            new_attr = args[1]
            if new_attr.lower() in ["todos", "all"]:
                new_attr = "all"
            if new_attr not in CODEX_ATTRIBUTES:
                match = next((k for k in CODEX_ATTRIBUTES if k.lower() == new_attr.lower()), None)
                if not match:
                    await update.message.reply_text(f"❌ Atributo `{new_attr}` não reconhecido. Use `/codex foco` para ver a lista.", parse_mode="Markdown")
                    return
                new_attr = match

            set_setting("codex_focus_attribute", new_attr)
            set_setting("codex_focus_enabled", True)
            set_setting("codex_focus_hunt", None)
            attr_label = CODEX_ATTRIBUTES.get(new_attr, new_attr)
            await update.message.reply_text(
                f"🎯 *Atributo do Codex alterado para:* *{attr_label}* (`{new_attr}`)\n"
                f"🟢 Foco automático ativado! Calculando prioridade...",
                parse_mode="Markdown"
            )
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    res = await check_and_advance_codex_focus(self.bot.tab, on_message=self.bot.on_message)
                    await self._report_codex_result(res, update.message.reply_text, label="Primeiro Alvo")
                except Exception as e:
                    await update.message.reply_text(f"❌ Erro ao alinhar alvo: {e}")
                finally:
                    self.bot.resume_hunt()

        elif cmd in ["fila", "queue", "lista"]:
            attr = get_setting("codex_focus_attribute", "critDmg")
            attr_label = CODEX_ATTRIBUTES.get(attr, attr)
            await update.message.reply_text(f"⏳ Consultando Codex para *{attr_label}*...", parse_mode="Markdown")
            avg_party_lvl = 0
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    avg_party_lvl = await get_party_average_level(self.bot.tab)
                    queue = await get_codex_attribute_queue(self.bot.tab, attribute=attr, max_party_level=avg_party_lvl if avg_party_lvl > 0 else None)
                except Exception as e:
                    queue = None
                    await update.message.reply_text(f"❌ Erro ao ler fila do Codex: {e}")
                finally:
                    self.bot.resume_hunt()

            if queue is None:
                return

            if not queue:
                await update.message.reply_text(f"🏆 Todas as entradas do atributo *{attr_label}* estão concluídas a 100%!", parse_mode="Markdown")
                return

            safe_count = sum(1 for item in queue if item.get("is_safe", True))
            lines = [
                f"📋 *FILA DE PRIORIDADE • CODEX*",
                f"🎯 Atributo: *{attr_label}*",
                f"🛡️ Nível Médio da Party: *Lv. {avg_party_lvl}*",
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━",
            ]
            for idx, item in enumerate(queue[:12], 1):
                h_name = item.get("hunt_name", item.get("entry_name"))
                pct = item.get("pct_str", "0%")
                bonus = item.get("bonus", "")
                lvl = item.get("hunt_level")
                is_safe = item.get("is_safe", True)
                if lvl:
                    status_lvl = f" · Lv. {lvl}+ ✅" if is_safe else f" · 🔒 Lv. {lvl}+ (Alto)"
                else:
                    status_lvl = ""

                lines.append(f"{idx}. *{h_name}* — `{pct}`{status_lvl}")
                if bonus:
                    lines.append(f"   🎁 {bonus}")

            if len(queue) > 12:
                lines.append(f"\n_... e mais {len(queue) - 12} hunts restantes._")

            lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━")
            lines.append(f"📊 Seguras para caçar: *{safe_count}* de *{len(queue)}* pendentes.")
            await update.message.reply_text("\n".join(lines), parse_mode="Markdown")

        elif cmd in ["entregar", "entrega", "drop"]:
            await update.message.reply_text("⏳ Verificando entregas pendentes no Codex...")
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    current_hunt = await get_current_hunt(self.bot.tab)
                    delivered, progress = await process_codex_routine(self.bot.tab, current_hunt, self.bot.on_message)
                    self.bot.hunt_stats.codex_progress = progress
                    if delivered:
                        await update.message.reply_text(f"📖 *Codex Entregue!* Recompensas coletadas.", parse_mode="Markdown")
                    else:
                        await update.message.reply_text(f"ℹ️ Nenhum item elegível para entrega no momento.")
                except Exception as e:
                    await update.message.reply_text(f"❌ Erro ao entregar itens: {e}")
                finally:
                    self.bot.resume_hunt()
        else:
            await self.show_codex_menu(update, context)

    @authorized_only
    @require_bot_running
    async def inline_button_handler(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        await query.answer()

        data = query.data
        if not data:
            return

        if self.action_lock.locked():
            await query.answer("⏳ Outra ação já está em andamento. Aguarde.", show_alert=True)
            return

        if data.startswith("task_"):
            parts = data.split("_")
            if len(parts) >= 3:
                categoria = parts[1]
                dificuldade = parts[2]
            else:
                categoria = None
                dificuldade = parts[1]

            label_cat = f" {categoria.capitalize()}" if categoria else ""
            await query.edit_message_text(f"⏳ Buscando e aceitando task{label_cat} ({dificuldade})...")

            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    success, msg = await accept_specific_task(self.bot.tab, dificuldade, category=categoria, on_message=self.bot.on_message)
                    if success:
                        await query.message.reply_text(f"✅ {msg}")
                    else:
                        await query.message.reply_text(f"⚠️ {msg}")
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro ao aceitar task: {e}")
                finally:
                    self.bot.resume_hunt()

        elif data.startswith("bp_"):
            dificuldade = data.split("_")[1]
            await query.edit_message_text(f"⏳ Buscando e aceitando missão do Passe ({dificuldade})...")

            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    success, msg = await choose_battlepass_mission(self.bot.tab, dificuldade, on_message=self.bot.on_message)
                    if success:
                        await query.message.reply_text(f"✅ {msg}")
                    else:
                        await query.message.reply_text(f"⚠️ {msg}")
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro ao aceitar missão do Passe: {e}")
                finally:
                    self.bot.resume_hunt()
        elif data == "btn_menu":
            await self.show_main_menu(update, context)

        elif data == "sub_hunts":
            await self.show_hunts_menu(update, context)

        elif data == "sub_missoes":
            await self.show_missoes_menu(update, context)

        elif data == "sub_treino":
            await self.show_treino_menu(update, context)

        elif data == "sub_party":
            await self.show_party_menu(update, context)

        elif data == "sub_ruinas":
            await self.show_ruinas_menu(update, context)

        elif data == "sub_arena":
            await self.show_arena_menu(update, context)

        elif data == "btn_ruinas":
            if self.action_lock.locked():
                await query.answer("⏳ Há outra ação em andamento. Aguarde.", show_alert=True)
                return
            await query.answer("⏳ Abrindo menu das Ruínas...")
            async with self.action_lock:
                try:
                    if not await open_ruinas_menu(self.bot.tab):
                        await query.message.reply_text(
                            "❌ Não consegui abrir o menu das Ruínas.",
                            reply_markup=InlineKeyboardMarkup(
                                [[InlineKeyboardButton("🔙 Menu Principal", callback_data="btn_menu")]]
                            ),
                        )
                        return
                    await self.show_ruinas_menu(update, context)
                    await close_ruinas_modal(self.bot.tab)
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro ao abrir Ruínas: {e}")

        elif data == "btn_arena":
            if self.action_lock.locked():
                await query.answer("⏳ Há outra ação em andamento. Aguarde.", show_alert=True)
                return
            await query.answer("⏳ Abrindo menu da Arena...")
            async with self.action_lock:
                try:
                    if not await open_arena_tab(self.bot.tab):
                        await query.message.reply_text(
                            "❌ Não consegui abrir o menu da Arena.",
                            reply_markup=InlineKeyboardMarkup(
                                [[InlineKeyboardButton("🔙 Menu Principal", callback_data="btn_menu")]]
                            ),
                        )
                        return
                    await self.show_arena_menu(update, context)
                    await close_arena_modal(self.bot.tab)
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro ao abrir Arena: {e}")

        elif data == "arena_fight":
            if self.action_lock.locked():
                await query.answer("⏳ Há outra ação em andamento. Aguarde.", show_alert=True)
                return
            await query.answer("⏳ Iniciando luta na Arena...")
            async with self.action_lock:
                try:
                    ok, msg = await arena_quick_fight(self.bot.tab, buy_charges=True)
                    await query.message.reply_text(f"{'✅' if ok else '❌'} {msg}")
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro na luta da Arena: {e}")

        elif data == "arena_friend":
            if self.action_lock.locked():
                await query.answer("⏳ Há outra ação em andamento. Aguarde.", show_alert=True)
                return
            await query.answer("⏳ Desafiando amigo (VIP)...")
            async with self.action_lock:
                try:
                    ok, msg = await challenge_friend_vip(self.bot.tab)
                    await query.message.reply_text(f"{'✅' if ok else '❌'} {msg}")
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro ao desafiar amigo: {e}")

        elif data == "arena_buy_charge":
            if self.action_lock.locked():
                await query.answer("⏳ Há outra ação em andamento. Aguarde.", show_alert=True)
                return
            await query.answer("⏳ Comprando carga de ataque...")
            async with self.action_lock:
                try:
                    ok = await buy_attack_charge(self.bot.tab)
                    await query.message.reply_text(f"{'✅' if ok else '❌'} {'Carga comprada!' if ok else 'Falha ao comprar carga.'}")
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro ao comprar carga: {e}")

        elif data == "arena_history":
            if self.action_lock.locked():
                await query.answer("⏳ Há outra ação em andamento. Aguarde.", show_alert=True)
                return
            await query.answer("⏳ Carregando histórico...")
            async with self.action_lock:
                try:
                    if not await open_arena_tab(self.bot.tab):
                        await query.message.reply_text("❌ Não consegui abrir a Arena.")
                        return
                    history = await get_arena_history(self.bot.tab, limit=10)
                    await close_arena_modal(self.bot.tab)
                    if not history:
                        await query.message.reply_text("📜 Histórico vazio ou não disponível.")
                        return
                    lines = ["📜 *Últimas 10 lutas:*\n"]
                    for h in history:
                        res_emoji = {"win": "✅", "loss": "❌", "draw": "➖"}.get(h.get("result"), "❓")
                        lines.append(f"{res_emoji} {h.get('opponent','?')} — {h.get('elo_change','?')} ({h.get('time','?')})")
                    await query.message.reply_text("\n".join(lines), parse_mode="Markdown")
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro ao carregar histórico: {e}")

        elif data == "sub_ruinas":
            tier = normalize_ruinas_tier(data.replace("ruinas_tier_", ""))
            await self._send_ruinas_tier_list(update, tier, edit=True)

        elif data == "ruinas_toggle_mult":
            ov = await read_ruinas_overview(self.bot.tab) or {}
            novo = 2 if (ov.get("mult_atual") or 1) == 1 else 1
            async with self.action_lock:
                atualizado = await set_ruinas_multiplier(self.bot.tab, novo)
            if atualizado is None:
                await query.answer("Não encontrei o seletor de multiplicador.", show_alert=True)
            else:
                await query.answer(f"Multiplicador agora é {novo}x.")
            await self.show_ruinas_menu(update, context)

        elif data == "ruinas_recommend":
            await self._handle_ruinas_recommend(update, context)

        elif data.startswith("ruinas_card_"):
            masmorra_id = data[len("ruinas_card_"):]
            tier = normalize_ruinas_tier(get_setting("ruinas_last_tier", "dificil"))
            await self.show_ruinas_confirm(update, masmorra_id, tier)

        elif data.startswith("ruinas_confirm_mult_"):
            masmorra_id, tier = parse_ruinas_callback(data, "ruinas_confirm_mult_")
            ov = await read_ruinas_overview(self.bot.tab) or {}
            novo = 2 if (ov.get("mult_atual") or 1) == 1 else 1
            async with self.action_lock:
                await set_ruinas_multiplier(self.bot.tab, novo)
            await self.show_ruinas_confirm(update, masmorra_id, tier)

        elif data.startswith("ruinas_enter_"):
            await self._handle_ruinas_enter(update, context, data)

        elif data == "sub_autoboss":
            await self.show_autoboss_menu(update, context)

        elif data == "sub_bossdiff":
            await self.show_bossdiff_menu(update, context)

        elif data.startswith("bossdiff_set_"):
            val = data.split("_")[-1]
            norm = normalize_difficulty(val)
            set_default_boss_difficulty(norm)
            if norm is None:
                await query.answer("Padrão do jogo restaurado.", show_alert=False)
            else:
                await query.answer(f"Dificuldade padrão: {norm}", show_alert=False)
            await self.show_bossdiff_menu(update, context)

        elif data == "bossdiff_clear":
            clear_boss_difficulties()
            await query.answer("Todas as dificuldades personalizadas foram limpas.", show_alert=False)
            await self.show_bossdiff_menu(update, context)

        elif data == "sub_acoes":
            await self.show_acoes_menu(update, context)

        elif data == "sub_defaulthunt":
            await self.show_defaulthunt_menu(update, context)

        elif data == "sub_eventos":
            await self.show_eventos_menu(update, context)

        elif data == "sub_natal":
            await self.show_natal_menu(update, context)

        elif data == "btn_natal_deliver":
            await query.answer("Entregando nas Renas...")
            if not self.bot.tab:
                await query.message.reply_text("⚠️ Navegador não conectado.")
                return
            from baiaidle.natal import deliver_renas
            async with self.action_lock:
                res = await deliver_renas(self.bot.tab, include_meta=True, close_after=True)
            delivered = res.get("delivered") or []
            mgr = self._get_natal_manager()
            if delivered:
                mgr.total_deliveries += len(delivered)
                mgr.last_run_msg = f"{len(delivered)} entrega(s) (manual)"
                detalhes = "\n".join(
                    f"• *{self._md(d['name'])}*" + (f": {self._md(d['notice'])}" if d.get("notice") else "")
                    for d in delivered
                )
                msg = f"🎄 *Entrega nas Renas concluída!*\n{detalhes}"
            else:
                mgr.last_run_msg = res.get("message", "Sem entregas")
                msg = f"ℹ️ {self._md(res.get('message', 'Nenhuma entrega realizada.'))}"
            if res.get("rewards_ready"):
                msg += "\n\n🎁 *Prêmios de estrela prontos:*\n• " + "\n• ".join(
                    self._md(x) for x in res["rewards_ready"]
                )
            if res.get("sleigh_ready"):
                msg += "\n\n🛷 *Trenó pronto para recolher!*"
            await query.message.reply_text(msg, parse_mode="Markdown")

        elif data == "btn_natal_toggle":
            mgr = self._get_natal_manager()
            if mgr.running:
                ok, msg = await mgr.stop()
            else:
                ok, msg = mgr.start()
            await query.answer(msg[:180])
            await self.show_natal_menu(update, context)

        elif data == "sub_natal_treno":
            await self.show_natal_treno_menu(update, context)

        elif data == "btn_natal_treno_dispatch":
            await query.answer("Despachando a rota mais eficiente...")
            if not self.bot.tab:
                await query.message.reply_text("⚠️ Navegador não conectado.")
                return
            from baiaidle.natal import dispatch_best_treno_route
            async with self.action_lock:
                res = await dispatch_best_treno_route(self.bot.tab, close_after=True)
            mgr = self._get_natal_manager()
            mgr.last_treno_msg = res.get("message", "")
            if res.get("dispatched"):
                mgr.total_dispatches += 1
            prefix = "✅ " if res.get("ok") else "ℹ️ "
            await query.message.reply_text(
                prefix + self._md(res.get("message", "Ação concluída.")),
                parse_mode="Markdown",
            )
            await self.show_natal_treno_menu(update, context)

        elif data == "sub_natal_trilha":
            await self.show_natal_trilha_menu(update, context)

        elif data == "btn_natal_trilha_claim":
            await query.answer("Resgatando prêmios da Trilha...")
            if not self.bot.tab:
                await query.message.reply_text("⚠️ Navegador não conectado.")
                return
            from baiaidle.natal import claim_trilha_rewards
            async with self.action_lock:
                res = await claim_trilha_rewards(self.bot.tab, close_after=True)
            claimed = res.get("claimed") or []
            if claimed:
                detalhes = "\n".join(
                    f"• *{self._md(c['name'])}*" + (f": {self._md(c['notice'])}" if c.get("notice") else "")
                    for c in claimed
                )
                msg = f"✨ *Prêmios resgatados na Trilha do Espírito!*\n{detalhes}"
            else:
                msg = f"ℹ️ {self._md(res.get('message', 'Nenhum prêmio liberado.'))}"
            await query.message.reply_text(msg, parse_mode="Markdown")

        elif data == "sub_natal_filhos":
            await self.show_natal_filhos_menu(update, context)

        elif data == "btn_natal_filho_fight":
            await query.answer("Iniciando luta contra o Filho do Dragão...")
            if not self.bot.tab:
                await query.message.reply_text("⚠️ Navegador não conectado.")
                return
            from baiaidle.natal import start_filho_boss
            async with self.action_lock:
                res = await start_filho_boss(self.bot.tab)
            prefix = "✅ " if res.get("ok") else "⚠️ "
            await query.message.reply_text(prefix + res.get("message", "Ação concluída."), parse_mode="Markdown")

        elif data == "btn_worldboss_status":
            await query.answer("Consultando World Boss...")
            if not self.bot.tab:
                await query.message.reply_text("⚠️ Navegador não conectado.")
                return
            from baiaidle.overlays import get_worldboss_modal_status
            async with self.action_lock:
                wb = await get_worldboss_modal_status(self.bot.tab, auto_open=True, close_after=True)
            if not wb.get("ok"):
                text = f"👹 *WORLD BOSS*\n━━━━━━━━━━━━━━━━━━━━━━━━━━\nℹ️ {self._md(wb.get('error', 'Indisponível.'))}"
                kb = [
                    [InlineKeyboardButton("🔄 Atualizar", callback_data="btn_worldboss_status")],
                    [InlineKeyboardButton("🔙 Eventos", callback_data="sub_eventos")],
                ]
                await query.message.reply_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode="Markdown")
                return
            if not wb.get("active"):
                idle_msg = self._md(wb.get("idle_text") or "Nenhum chefe solto no mundo agora.")
                text = f"👹 *WORLD BOSS*\n━━━━━━━━━━━━━━━━━━━━━━━━━━\nℹ️ {idle_msg}"
                kb = [
                    [InlineKeyboardButton("🔄 Atualizar", callback_data="btn_worldboss_status")],
                    [InlineKeyboardButton("🔙 Eventos", callback_data="sub_eventos")],
                ]
                await query.message.reply_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode="Markdown")
                return
            lines = [
                "👹 *WORLD BOSS*",
                "━━━━━━━━━━━━━━━━━━━━━━━━━━",
                f"*{self._md(wb.get('name') or 'Chefe do Mundo')}*",
            ]
            if wb.get("hp_pct"):
                lines.append(f"❤️ HP: *{self._md(wb['hp_pct'])}*")
            if wb.get("when"):
                lines.append(f"⏱️ Status: {self._md(wb['when'])}")
            if wb.get("entries"):
                lines.append(f"🎟️ Entradas: *{self._md(wb['entries'])}*")
            if wb.get("best_damage"):
                lines.append(f"⚔️ {self._md(wb['best_damage'])}")
            if wb.get("req"):
                lines.append(f"📋 {self._md(wb['req'])}")
            lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━")
            if wb.get("can_enter"):
                lines.append(f"✅ Liberado: *{self._md(wb.get('button_text') or 'Entrar')}*")
                row_act = [InlineKeyboardButton("⚔️ Entrar no World Boss", callback_data="btn_worldboss_enter")]
            else:
                lines.append(f"⛔ {self._md(wb.get('button_text') or 'Indisponível')}")
                row_act = [InlineKeyboardButton("🔄 Verificar novamente", callback_data="btn_worldboss_status")]
            kb = [
                row_act,
                [
                    InlineKeyboardButton("🔄 Atualizar", callback_data="btn_worldboss_status"),
                    InlineKeyboardButton("🔙 Eventos", callback_data="sub_eventos"),
                ],
            ]
            await query.message.reply_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(kb), parse_mode="Markdown")

        elif data == "btn_worldboss_enter":
            await query.answer("Tentando entrar no World Boss...")
            if not self.bot.tab:
                await query.message.reply_text("⚠️ Navegador não conectado.")
                return
            from baiaidle.overlays import enter_worldboss
            async with self.action_lock:
                res = await enter_worldboss(self.bot.tab)
            prefix = "✅ " if res.get("ok") else "⚠️ "
            await query.message.reply_text(prefix + res.get("message", "Ação concluída."), parse_mode="Markdown")

        elif data == "sub_twitch":
            await self.show_twitch_menu(update, context)

        elif data == "sub_expedicao":
            await self.show_expedicao_menu(update, context)

        elif data == "btn_twitch_start":
            await query.answer("Iniciando chat da Twitch...")
            async with self.action_lock:
                ok, msg = await self.bot.start_twitch(on_message=self.send_hunt_msg)
            await query.message.reply_text(("✅ " if ok else "⚠️ ") + msg)
            await self.show_twitch_menu(update, context)

        elif data == "btn_twitch_stop":
            await query.answer("Parando chat da Twitch...")
            async with self.action_lock:
                ok, msg = await self.bot.stop_twitch(on_message=self.send_hunt_msg)
            await query.message.reply_text(("✅ " if ok else "⚠️ ") + msg)
            await self.show_twitch_menu(update, context)

        elif data == "btn_twitch_check":
            await query.answer("Verificando a contagem no jogo...")
            async with self.action_lock:
                ok, msg = await self.bot.check_twitch_status()
            await query.message.reply_text(msg)
            await self.show_twitch_menu(update, context)

        elif data == "btn_twitch_shop":
            await query.answer("Consultando a Loja da Twitch...")
            await self.show_twitch_shop(update, context)

        elif data.startswith("twshop_buy_"):
            await query.answer()
            await self.show_twitch_shop_confirm(update, context, data[len("twshop_buy_"):])

        elif data.startswith("twshop_confirm_"):
            await self.confirm_twitch_purchase(update, context, data[len("twshop_confirm_"):])

        elif data == "btn_pause_toggle":
            if self.bot.is_hunt_running():
                self.bot.pause_hunt()
                await query.answer("⏸️ Hunt pausada! Vendas automáticas suspensas.", show_alert=True)
            else:
                self.bot.resume_hunt()
                await query.answer("▶️ Hunt retomada! Vendas automáticas ativas.", show_alert=True)
            await self.show_main_menu(update, context)

        elif data == "btn_retornar_hunt":
            target_hunt = getattr(self.bot.hunt_stats, "default_hunt", None) or "Infernal Demon"
            await query.answer(f"🏹 Retornando para {target_hunt}...", show_alert=False)
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    success, msg = await change_hunt(self.bot.tab, target_hunt)
                    if success:
                        await self._reset_hunt_analyzer()
                        if hasattr(self.bot, "hunt_stats"):
                            self.bot.hunt_stats.is_in_training = False
                            self.bot.hunt_stats.training_type = ""
                            self.bot.hunt_stats.force_sell = True
                            self.bot.hunt_stats.force_action = None
                            self.bot.hunt_stats.manual_hunt_override = True
                        await query.message.reply_text(f"✅ Retornado para *{target_hunt}* com sucesso!\n⚡ Venda automática retomada.", parse_mode="Markdown")
                    else:
                        await query.message.reply_text(f"❌ Falha ao ir para hunt: {msg}")
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro ao mudar de hunt: {e}")
                finally:
                    self.bot.resume_hunt()

        elif data == "set_defhunt_current":
            current = await get_current_hunt_with_tier(self.bot.tab) if self.bot.tab else ""
            if current and current.lower() not in ["hunt desconhecida", "treino online", "casa", "cidade"]:
                self.bot.hunt_stats.default_hunt = current
                set_setting("default_hunt", current)
                await query.answer(f"✅ Hunt padrão definida: {current}", show_alert=True)
            else:
                await query.answer("⚠️ Local atual inválido para hunt padrão.", show_alert=True)
            await self.show_hunts_menu(update, context)

        elif data.startswith("set_defhunt_"):
            chosen = data.replace("set_defhunt_", "").strip()
            self.bot.hunt_stats.default_hunt = chosen
            set_setting("default_hunt", chosen)
            await query.answer(f"✅ Hunt padrão definida: {chosen}", show_alert=True)
            await self.show_hunts_menu(update, context)

        elif data == "btn_action_passe":
            if self.action_lock.locked():
                await query.answer("⏳ Outra ação em andamento. Aguarde.", show_alert=True)
                return
            await query.answer("⏳ Processando missões do Passe...", show_alert=False)
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    hunt_de_inicio = await get_current_hunt_with_tier(self.bot.tab)
                    success, msg = await process_battlepass(self.bot.tab, self.bot.on_message)
                    if msg in ["finalizado", "nenhuma_nova", "aguardando_escolha"]:
                        if msg != "aguardando_escolha":
                            await change_hunt(self.bot.tab, hunt_de_inicio)
                            if hasattr(self.bot, "hunt_stats"):
                                self.bot.hunt_stats.is_in_training = False
                                self.bot.hunt_stats.training_type = ""
                                self.bot.hunt_stats.force_sell = True
                            await query.message.reply_text(f"✅ Missões do Passe finalizadas!\nRetornando para a hunt: {hunt_de_inicio}\n⚡ Venda automática retomada.")
                    elif success and msg == "recuperada":
                        pass
                    elif success:
                        if hasattr(self.bot, "hunt_stats"):
                            self.bot.hunt_stats.is_in_training = False
                            self.bot.hunt_stats.training_type = ""
                            self.bot.hunt_stats.force_sell = True
                        await query.message.reply_text(f"✅ {msg}\n⚡ Venda automática retomada.")
                    else:
                        await query.message.reply_text(f"⚠️ Aviso: {msg}")
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro ao processar passe: {e}")
                finally:
                    self.bot.resume_hunt()

        elif data == "btn_toggle_auto_missions":
            cur = get_setting("auto_missions_after_boss", True)
            new_val = not cur
            set_setting("auto_missions_after_boss", new_val)
            st_text = "ativado" if new_val else "desativado"
            await query.answer(f"⚙️ Auto Missões {st_text}!", show_alert=True)
            await self.show_missoes_menu(update, context)

        elif data == "btn_action_halloween":
            if self.action_lock.locked():
                await query.answer("⏳ Outra ação em andamento. Aguarde.", show_alert=True)
                return
            await query.answer("🎃 Verificando Invasão...", show_alert=False)
            await query.message.reply_text("⏳ Verificando e entrando na Invasão de Halloween...")
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    success, msg = await enter_halloween_invasion(self.bot.tab, on_message=self.bot.on_message)
                    if success:
                        await query.message.reply_text(f"✅ {msg}")
                    else:
                        await query.message.reply_text(f"⚠️ {msg}")
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro ao entrar na invasão: {e}")
                finally:
                    self.bot.resume_hunt()

        elif data == "btn_toggle_auto_halloween":
            cur = get_setting("auto_halloween_invasion", True)
            new_val = not cur
            set_setting("auto_halloween_invasion", new_val)
            st_text = "ativada" if new_val else "desativada"
            await query.answer(f"🎃 Auto Invasão {st_text}!", show_alert=True)
            await self.show_missoes_menu(update, context)

        elif data == "btn_run_auto_missions":
            if self.action_lock.locked():
                await query.answer("⏳ Outra ação em andamento. Aguarde.", show_alert=True)
                return
            await query.answer("🚀 Verificando Auto Missões...", show_alert=False)
            await query.message.reply_text("⏳ Verificando missões do Passe e Tasks da Guilda...")
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    await self.run_auto_missions(on_message=self.bot.on_message)
                    if hasattr(self.bot, "hunt_stats") and self.bot.hunt_stats:
                        self.bot.hunt_stats.is_in_training = False
                        self.bot.hunt_stats.training_type = ""
                        self.bot.hunt_stats.force_sell = True
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro ao executar auto missões: {e}")
                finally:
                    self.bot.resume_hunt()

        elif data == "btn_action_guild":
            if self.action_lock.locked():
                await query.answer("⏳ Outra ação em andamento. Aguarde.", show_alert=True)
                return
            await query.answer("⏳ Processando tasks da Guilda...", show_alert=False)
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    success, msg = await process_guild_tasks(self.bot.tab, self.bot.on_message)
                    if msg == "aguardando_escolha":
                        pass
                    elif msg in ["limite_atingido", "nenhuma_nova"]:
                        await query.message.reply_text("✅ Nenhuma task nova disponível na Guilda.")
                    elif success and msg == "recuperada":
                        pass
                    elif success:
                        await query.message.reply_text(f"✅ {msg}")
                    else:
                        await query.message.reply_text(f"⚠️ Aviso: {msg}")
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro ao processar task da guild: {e}")
                finally:
                    self.bot.resume_hunt()

        elif data == "btn_action_daily":
            if self.action_lock.locked():
                await query.answer("⏳ Outra ação em andamento. Aguarde.", show_alert=True)
                return
            await query.answer("⏳ Verificando Daily Reward...", show_alert=False)
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    claimed = await collect_daily_reward(
                        self.bot.tab,
                        self.bot.on_message,
                        bot=self.bot,
                        action_lock=self.action_lock,
                    )
                    if not claimed:
                        await query.message.reply_text("⏳ A recompensa diária ainda não está disponível.")
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro ao coletar a daily: {e}")
                finally:
                    self.bot.resume_hunt()

        elif data == "btn_action_expedicao_create":
            if self.action_lock.locked():
                await query.answer("⏳ Outra ação em andamento. Aguarde.", show_alert=True)
                return
            await query.answer("🚀 Criando sala de expedição...", show_alert=False)
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    res = await create_expedition_room(
                        self.bot.tab,
                        room_name="Go 10",
                        auto_start=10,
                        target_level=None,
                        action_lock=None,
                    )
                    if res.get("status") == "created":
                        lvl = res.get("level_selected")
                        await query.message.reply_text(
                            f"✅ *Sala de Expedição Criada!*\n\n"
                            f"🏷️ *Nome:* `Go 10`\n"
                            f"🏆 *Nível da Run:* `{lvl}` (Maior disponível)\n"
                            f"👥 *Início Automático:* `10 jogadores`\n"
                            f"📊 *Escada:* {res.get('ladder_label', 'N/A')}",
                            parse_mode="Markdown",
                        )
                    elif res.get("status") == "cooldown":
                        cd = res.get("cooldown_note", "Em cooldown.")
                        lvl = res.get("level_selected")
                        await query.message.reply_text(
                            f"⏳ *Expedição em Cooldown*\n\n"
                            f"⚠️ A sala *Go 10* foi configurada no nível *{lvl}*, mas o botão *Criar e entrar* está desabilitado:\n"
                            f"🕒 `{cd}`\n\n"
                            f"A run de hoje já foi utilizada ou está em espera até a meia-noite.",
                            parse_mode="Markdown",
                        )
                    else:
                        await query.message.reply_text(f"❌ Erro ao criar sala: {res.get('message', 'Erro desconhecido')}")
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro na expedição: {e}")
                finally:
                    self.bot.resume_hunt()

        elif data in ["btn_expedicao_rooms", "btn_expedicao_rooms_all"]:
            if self.action_lock.locked():
                await query.answer("⏳ Outra ação em andamento. Aguarde.", show_alert=True)
                return
            only_fit = (data == "btn_expedicao_rooms")
            await query.answer("🔍 Buscando salas de expedição...", show_alert=False)
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    res = await list_expedition_rooms(self.bot.tab, only_fit=only_fit)
                finally:
                    self.bot.resume_hunt()
            await self._render_expedition_rooms_menu(update, res, only_fit=only_fit, edit=True)

        elif data.startswith("exp_join_"):
            if self.auto_boss_instance and self.auto_boss_instance.state.running:
                await query.answer("⚠️ AutoBoss em execução.", show_alert=True)
                return
            if self.action_lock.locked():
                await query.answer("⏳ Outra ação em andamento. Aguarde.", show_alert=True)
                return
            try:
                room_idx = int(data.replace("exp_join_", "").strip())
            except ValueError:
                await query.answer("Sala inválida.", show_alert=True)
                return
            target_room = next((r for r in self._last_expedition_rooms if r.get("index") == room_idx), None)
            if not target_room:
                await query.answer("⚠️ Lista expirada. Atualize as salas.", show_alert=True)
                return
            await query.answer(f"🚪 Entrando em {target_room.get('name')}...", show_alert=False)
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    res = await join_expedition_room(
                        self.bot.tab,
                        room_name=target_room.get("name", ""),
                        leader=target_room.get("leader", ""),
                        level=target_room.get("level"),
                    )
                finally:
                    self.bot.resume_hunt()
            if res.get("success"):
                await query.message.reply_text(
                    f"✅ *{res.get('message')}*\n👥 {res.get('members_count', '')}",
                    parse_mode="Markdown",
                )
                await self.show_expedicao_menu(update, context)
            else:
                await query.message.reply_text(f"⚠️ {res.get('message')}")

        elif data in ["sub_expedicao", "btn_action_expedicao_status"]:
            await self.show_expedicao_menu(update, context)

        elif data == "btn_expedicao_leave":
            await query.answer("Saindo do grupo de expedição...")
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    res = await leave_expedition_lobby(self.bot.tab)
                    if res.get("success"):
                        await query.message.reply_text(f"🚪 {res.get('message')}")
                    else:
                        await query.message.reply_text(f"⚠️ {res.get('message')}")
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro ao sair: {e}")
                finally:
                    self.bot.resume_hunt()
            await self.show_expedicao_menu(update, context)

        elif data == "sub_expedicao_chars":
            await query.answer("Carregando personagens...", show_alert=False)
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    chars = await list_expedition_characters(self.bot.tab)
                finally:
                    self.bot.resume_hunt()

            def_char = get_setting("expedition_default_character", "")
            def_str = f"*{def_char}*" if def_char else "_Nenhum (usa o ativo no jogo)_"

            kb = []
            row = []
            for c in chars:
                voc = c.get('vocation', '')
                tip = c.get('tip', '')
                name_clean = tip.split('(')[0].strip() if tip else voc
                lbl = f"{voc} - {name_clean}"
                row.append(InlineKeyboardButton(lbl, callback_data=f"btn_set_expchar_{voc}"))
                if len(row) == 2:
                    kb.append(row)
                    row = []
            if row:
                kb.append(row)
            kb.append([InlineKeyboardButton("❌ Limpar Padrão", callback_data="btn_set_expchar_clear")])
            kb.append([InlineKeyboardButton("🔙 Voltar à Expedição", callback_data="sub_expedicao")])

            text = (
                f"👤 *Selecione o Personagem Padrão para Expedições*\n\n"
                f"📌 *Padrão Atual:* {def_str}\n\n"
                f"Clique em um personagem abaixo para fixá-lo como o padrão:"
            )
            await self.show_or_edit_menu(update, text, InlineKeyboardMarkup(kb))

        elif data.startswith("btn_set_expchar_"):
            val = data.replace("btn_set_expchar_", "")
            if val == "clear":
                set_setting("expedition_default_character", "")
                await query.answer("Personagem padrão limpo!", show_alert=True)
            else:
                set_setting("expedition_default_character", val)
                await query.answer(f"Personagem padrão definido: {val}!", show_alert=True)

            await self.show_expedicao_menu(update, context)

        elif data == "sub_codex":
            await self.show_codex_menu(update, context)

        elif data == "btn_codex_toggle":
            curr = get_setting("codex_focus_enabled", False)
            set_setting("codex_focus_enabled", not curr)
            if not curr:
                await query.answer("🟢 Foco no Codex ativado!")
                async with self.action_lock:
                    self.bot.pause_hunt()
                    try:
                        res = await check_and_advance_codex_focus(self.bot.tab, on_message=self.bot.on_message)
                        await self._report_codex_result(res, query.message.reply_text)
                    except Exception as e:
                        print(f"Erro ao avançar foco do Codex: {e}")
                    finally:
                        self.bot.resume_hunt()
            else:
                await query.answer("🔴 Foco no Codex desativado.")
                set_setting("codex_focus_hunt", None)
            await self.show_codex_menu(update, context)

        elif data.startswith("btn_codex_set_"):
            attr = data.replace("btn_codex_set_", "")
            if attr in CODEX_ATTRIBUTES:
                set_setting("codex_focus_attribute", attr)
                set_setting("codex_focus_enabled", True)
                set_setting("codex_focus_hunt", None)
                await query.answer(f"🎯 Foco: {CODEX_ATTRIBUTES.get(attr, attr)}!", show_alert=False)
                async with self.action_lock:
                    self.bot.pause_hunt()
                    try:
                        res = await check_and_advance_codex_focus(self.bot.tab, on_message=self.bot.on_message)
                        await self._report_codex_result(res, query.message.reply_text)
                    except Exception as e:
                        print(f"Erro ao alinhar foco após clique: {e}")
                    finally:
                        self.bot.resume_hunt()
                await self.show_codex_menu(update, context)

        elif data == "btn_codex_queue":
            attr = get_setting("codex_focus_attribute", "critDmg")
            attr_label = CODEX_ATTRIBUTES.get(attr, attr)
            await query.answer("⏳ Carregando fila...")
            avg_party_lvl = 0
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    avg_party_lvl = await get_party_average_level(self.bot.tab)
                    queue = await get_codex_attribute_queue(self.bot.tab, attribute=attr, max_party_level=avg_party_lvl if avg_party_lvl > 0 else None)
                except Exception as e:
                    queue = None
                    await query.message.reply_text(f"❌ Erro ao ler fila: {e}")
                finally:
                    self.bot.resume_hunt()

            if queue is not None:
                if not queue:
                    text_q = f"🏆 Todas as entradas de *{attr_label}* estão concluídas a 100%!"
                else:
                    safe_count = sum(1 for item in queue if item.get("is_safe", True))
                    lines = [
                        f"📋 *FILA DE PRIORIDADE • CODEX*",
                        f"🎯 Atributo: *{attr_label}*",
                        f"🛡️ Nível Médio da Party: *Lv. {avg_party_lvl}*",
                        f"━━━━━━━━━━━━━━━━━━━━━━━━━━",
                    ]
                    for idx, item in enumerate(queue[:10], 1):
                        h_name = item.get("hunt_name", item.get("entry_name"))
                        pct = item.get("pct_str", "0%")
                        bonus = item.get("bonus", "")
                        lvl = item.get("hunt_level")
                        is_safe = item.get("is_safe", True)
                        if lvl:
                            status_lvl = f" · Lv. {lvl}+ ✅" if is_safe else f" · 🔒 Lv. {lvl}+ (Alto)"
                        else:
                            status_lvl = ""

                        lines.append(f"{idx}. *{h_name}* — `{pct}`{status_lvl}")
                        if bonus:
                            lines.append(f"   🎁 {bonus}")
                    if len(queue) > 10:
                        lines.append(f"\n_... e mais {len(queue) - 10} hunts restantes._")
                    lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━")
                    lines.append(f"📊 Seguras para caçar: *{safe_count}* de *{len(queue)}* pendentes.")
                    text_q = "\n".join(lines)

                kb = [
                    [InlineKeyboardButton("🔙 Voltar ao Codex", callback_data="sub_codex")],
                    [InlineKeyboardButton("🏠 Menu Principal", callback_data="btn_menu")]
                ]
                await self.show_or_edit_menu(update, text_q, InlineKeyboardMarkup(kb))

        elif data in ["btn_action_codex", "btn_codex_deliver"]:
            if self.action_lock.locked():
                await query.answer("⏳ Outra ação em andamento. Aguarde.", show_alert=True)
                return
            await query.answer("⏳ Verificando entregas no Codex...", show_alert=False)
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    current_hunt = await get_current_hunt(self.bot.tab)
                    if current_hunt and current_hunt != "Hunt Desconhecida":
                        delivered, progress = await process_codex_routine(self.bot.tab, current_hunt, self.bot.on_message)
                        self.bot.hunt_stats.codex_progress = progress
                        if delivered:
                            await query.message.reply_text(f"📖 *Codex Entregue!* Recompensas coletadas em {current_hunt}.", parse_mode="Markdown")
                        elif progress:
                            await query.message.reply_text(f"📖 *Progresso do Codex ({current_hunt}):* {progress}", parse_mode="Markdown")
                        else:
                            await query.message.reply_text(f"ℹ️ Nenhum drop pendente de Codex para entregar em {current_hunt}.")
                    else:
                        await query.message.reply_text("⚠️ Não foi possível identificar a hunt atual para o Codex.")
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro ao processar Codex: {e}")
                finally:
                    self.bot.resume_hunt()

        elif data == "btn_status_detail":
            await query.answer()
            await self.status(update, context)

        elif data == "btn_reset_stats":
            await self._reset_hunt_analyzer()
            self.bot.hunt_stats.reset()
            await query.answer("🧹 Estatísticas e Analyzer resetados com sucesso!", show_alert=True)
            await self.show_party_menu(update, context)

        elif data == "btn_autoboss_stop":
            if not self.auto_boss_instance or not self.auto_boss_instance.state.running:
                await query.answer("ℹ️ AutoBoss não está em execução.", show_alert=True)
                return
            await self.auto_boss_instance.stop()
            self.auto_boss_instance = None
            if self.bot:
                self.bot.auto_boss_instance = None
                if hasattr(self.bot, "touch_activity"):
                    self.bot.touch_activity()
            self.bot.resume_hunt()
            await query.answer("⏹️ AutoBoss interrompido! Hunt retomada.", show_alert=True)
            await self.show_autoboss_menu(update, context)

        elif data == "btn_autoboss_on":
            set_preset_enabled(True)
            start_autoboss_scheduler(self)
            await query.answer("🟢 AutoBoss às 00h ativado!", show_alert=True)
            await self.show_autoboss_menu(update, context)

        elif data == "btn_autoboss_off":
            set_preset_enabled(False)
            stop_autoboss_scheduler()
            await query.answer("🔴 AutoBoss às 00h desativado!", show_alert=True)
            await self.show_autoboss_menu(update, context)

        elif data == "btn_bosses_list":
            if self.action_lock.locked():
                await query.answer("⏳ Outra ação em andamento. Aguarde.", show_alert=True)
                return
            await query.answer("⏳ Carregando bosses...", show_alert=False)
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    boss_items = await get_boss_list(self.bot.tab)
                    if not boss_items:
                        await query.message.reply_text("❌ Nenhum boss encontrado ou falha ao abrir o menu.")
                    else:
                        lines = format_boss_list(boss_items)
                        msg = "\n".join(lines)
                        kb = InlineKeyboardMarkup([
                            [InlineKeyboardButton("🚀 Iniciar AutoBoss", callback_data="btn_autoboss")],
                            [InlineKeyboardButton("🔙 Menu AutoBoss", callback_data="sub_autoboss")],
                        ])
                        await self._send_safe_message(self.chat_id, msg, reply_markup=kb, parse_mode="Markdown")
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro ao listar bosses: {e}")
                finally:
                    self.bot.resume_hunt()

        elif data == "btn_treino":
            self.bot.hunt_stats.force_action = "treino"
            await query.message.reply_text("🧘‍♂️ *Comando recebido!*\nO bot interromperá as vendas para ir ao Treino Online instantaneamente.", parse_mode="Markdown")

        elif data == "btn_casa":
            self.bot.hunt_stats.force_action = "casa"
            await query.message.reply_text("🏠 *Comando recebido!*\nO bot interromperá as vendas para ir à Casa instantaneamente.", parse_mode="Markdown")

        elif data == "btn_print":
            msg = await query.message.reply_text("⏳ Capturando tela do jogo...")
            file_path = Path("screenshot_temp.png")
            try:
                if not self.bot.tab:
                    await msg.edit_text("❌ A aba do jogo não está disponível no momento.")
                    return
                await self.bot.tab.take_screenshot(str(file_path))
                with open(file_path, "rb") as photo:
                    await query.message.reply_photo(photo=photo, caption="🖥️ Print da tela atual!")
                await msg.delete()
            except Exception as e:
                await msg.edit_text(f"❌ Erro ao capturar a tela: {e}")
            finally:
                file_path.unlink(missing_ok=True)

        elif data == "btn_recuperar":
            await query.message.reply_text("🔍 *Verificando estado da página, telas de boas-vindas e sessão...*", parse_mode="Markdown")
            async with self.action_lock:
                try:
                    success, msg_rec = await self.bot.trigger_recovery()
                    if success:
                        await query.message.reply_text(f"✅ *Rotina de Recuperação Executada!*\n{msg_rec}", parse_mode="Markdown")
                    else:
                        await query.message.reply_text(f"⚠️ *Aviso na Recuperação:*\n{msg_rec}", parse_mode="Markdown")
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro ao executar recuperação: {e}")

        elif data == "btn_restart_game":
            await query.message.reply_text("🔄 *Recarregando a página do jogo e reiniciando a sessão...*", parse_mode="Markdown")
            async with self.action_lock:
                try:
                    success, msg_rec = await self.bot.restart_page_session()
                    if success:
                        await query.message.reply_text(f"✅ *Página reiniciada com sucesso!*\n{msg_rec}", parse_mode="Markdown")
                    else:
                        await query.message.reply_text(f"⚠️ *Aviso ao reiniciar:*\n{msg_rec}", parse_mode="Markdown")
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro ao reiniciar página: {e}")

        elif data == "btn_party":
            await self._reply_party_details(query.message)

        elif data == "btn_arvore_status":
            await query.answer("⏳ Atualizando status da árvore...", show_alert=False)
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    status_list = await get_tree_status(self.bot.tab)
                except Exception:
                    status_list = []
                finally:
                    self.bot.resume_hunt()

            auto_on = get_setting("auto_tree_enabled", True)
            st_icon = "🟢 Ativado" if auto_on else "🔴 Desativado"
            lines = [
                "🌳 *SISTEMA • ÁRVORE DE HABILIDADES*",
                "━━━━━━━━━━━━━━━━━━━━━━━━━━",
                f"⚙️ *Alocação Automática:* {st_icon}",
                "",
                "👥 *Status dos Personagens:*",
            ]
            if status_list:
                for s in status_list:
                    pts = s.get("points", 0)
                    spent = s.get("spent", 0)
                    title = s.get("title", f"Personagem {s.get('index')}")
                    if pts > 0:
                        lines.append(f"• *{title}*: `{pts} pts disponíveis` (Gastos: {spent}) ⚠️")
                    else:
                        lines.append(f"• *{title}*: `0 pts disponíveis` (Gastos: {spent}) ✅")
            else:
                lines.append("⚠️ Não foi possível ler as informações da árvore.")

            lines.extend([
                "",
                "🎯 *Prioridades Configuradas:*",
                "• *Royal MS*: Dano Mágico & Crítico ➔ Avatar of Storm",
                "• *Royal Eir*: Cura & Dano Mágico ➔ Avatar of Nature",
                "• *Royal Tyr*: Defesa, Armadura & HP ➔ Avatar of Steel",
                "• *Royal Paladin (RP)*: Dano Físico/Sagrado & Double Shot ➔ Avatar of Light",
                "• *Royal Monk (EM)*: Dano Físico (punho), Crítico & Double Shot ➔ Avatar of Balance",
            ])
            keyboard = [
                [
                    InlineKeyboardButton("🚀 Alocar Pontos Agora", callback_data="btn_arvore_run"),
                    InlineKeyboardButton("⚙️ " + ("Desativar" if auto_on else "Ativar"), callback_data="btn_arvore_toggle"),
                ],
                [
                    InlineKeyboardButton("🔄 Atualizar Status", callback_data="btn_arvore_status"),
                    InlineKeyboardButton("🔙 Menu Principal", callback_data="btn_menu"),
                ],
            ]
            await query.edit_message_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

        elif data == "btn_arvore_toggle":
            cur = get_setting("auto_tree_enabled", True)
            set_setting("auto_tree_enabled", not cur)
            new_st = "🟢 Ativado" if not cur else "🔴 Desativado"
            await query.answer(f"Auto Árvore: {new_st}", show_alert=True)
            auto_on = not cur
            st_icon = "🟢 Ativado" if auto_on else "🔴 Desativado"
            lines = [
                "🌳 *SISTEMA • ÁRVORE DE HABILIDADES*",
                "━━━━━━━━━━━━━━━━━━━━━━━━━━",
                f"⚙️ *Alocação Automática:* {st_icon}",
                "",
                "🎯 *Prioridades Configuradas:*",
                "• *Royal MS*: Dano Mágico & Crítico ➔ Avatar of Storm",
                "• *Royal Eir*: Cura & Dano Mágico ➔ Avatar of Nature",
                "• *Royal Tyr*: Defesa, Armadura & HP ➔ Avatar of Steel",
                "• *Royal Paladin (RP)*: Dano Físico/Sagrado & Double Shot ➔ Avatar of Light",
                "• *Royal Monk (EM)*: Dano Físico (punho), Crítico & Double Shot ➔ Avatar of Balance",
            ]
            keyboard = [
                [
                    InlineKeyboardButton("🚀 Alocar Pontos Agora", callback_data="btn_arvore_run"),
                    InlineKeyboardButton("⚙️ " + ("Desativar" if auto_on else "Ativar"), callback_data="btn_arvore_toggle"),
                ],
                [
                    InlineKeyboardButton("🔄 Atualizar Status", callback_data="btn_arvore_status"),
                    InlineKeyboardButton("🔙 Menu Principal", callback_data="btn_menu"),
                ],
            ]
            await query.edit_message_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

        elif data == "btn_arvore_run":
            await query.answer("⏳ Alocando pontos da árvore...", show_alert=False)
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    res = await run_auto_tree(self.bot.tab, force=True)
                    if res.get("allocated_total", 0) > 0:
                        lines = []
                        for d in res.get("details", []):
                            lines.append(f"• *{d['title']}*: +{d['spent']} pts ➔ {', '.join(d['nodes'])}")
                        msg = "🌳 *Árvore de Habilidades Atualizada!*\n\n" + "\n".join(lines)
                        await query.message.reply_text(msg, parse_mode="Markdown")
                    else:
                        await query.message.reply_text("ℹ️ Nenhum personagem possuía pontos disponíveis para alocar no momento.")
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro ao alocar pontos: {e}")
                finally:
                    self.bot.resume_hunt()

        elif data == "btn_hunts":
            if self.action_lock.locked():
                await query.answer("⏳ Há outra ação em andamento. Aguarde.", show_alert=True)
                return
            await query.message.reply_text("⏳ Capturando lista de Hunts (Normal, Nightmare e Hell)...")
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    current = await get_current_hunt_with_tier(self.bot.tab)
                    hunts_data = await get_hunts_list(self.bot.tab, force_refresh=True)
                    if not hunts_data:
                        await query.message.reply_text("❌ Nenhuma hunt encontrada.")
                    else:
                        await self._send_hunts_tier_menu(update, hunts_data, current, edit=False)
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro ao listar hunts: {e}")
                finally:
                    self.bot.resume_hunt()

        elif data == "hunts_tiers_menu":
            current = await get_current_hunt_with_tier(self.bot.tab) if self.bot.tab else "Desconhecida"
            hunts_data = await get_hunts_list(self.bot.tab, force_refresh=False)
            await self._send_hunts_tier_menu(update, hunts_data, current, edit=True)

        elif data.startswith("hunts_tier_"):
            parts = data.split("_")
            # hunts_tier_<tier>_<page>
            tier_key = normalize_tier(parts[2] if len(parts) > 2 else "normal")
            page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
            current = await get_current_hunt_with_tier(self.bot.tab) if self.bot.tab else "Desconhecida"
            hunts_data = await get_hunts_list(self.bot.tab, force_refresh=False)
            await self._send_hunts_tier_list(update, hunts_data, current, tier_key, page=page, edit=True)

        elif data.startswith("hunts_go_"):
            if self.auto_boss_instance and self.auto_boss_instance.state.running:
                await query.answer("⚠️ AutoBoss em execução.", show_alert=True)
                return
            if self.action_lock.locked():
                await query.answer("⏳ Há outra ação em andamento. Aguarde.", show_alert=True)
                return
            idx_str = data.replace("hunts_go_", "").strip()
            await query.answer(f"⏳ Indo para hunt #{idx_str}...")
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    success, msg = await change_hunt(self.bot.tab, idx_str)
                    if success:
                        await self._reset_hunt_analyzer()
                        if hasattr(self.bot, "hunt_stats"):
                            self.bot.hunt_stats.is_in_training = False
                            self.bot.hunt_stats.training_type = ""
                            self.bot.hunt_stats.force_sell = True
                            self.bot.hunt_stats.force_action = None
                            self.bot.hunt_stats.manual_hunt_override = True
                        await query.message.reply_text(f"✅ {msg}\n🔄 Estatísticas e Analyzer resetados!\n⚡ Venda automática retomada.")
                    else:
                        await query.message.reply_text(f"❌ {msg}")
                except Exception as e:
                    await query.message.reply_text(f"❌ Erro ao mudar de hunt: {e}")
                finally:
                    self.bot.resume_hunt()

        elif data == "btn_autoboss":
            if self.auto_boss_instance and self.auto_boss_instance.state.running:
                await query.answer("⚠️ AutoBoss já está rodando!", show_alert=True)
                return
            preset = load_autoboss_preset()
            indices = preset.get("boss_indices", [])
            if not indices:
                await query.message.reply_text("ℹ️ Nenhuma lista predefinida configurada. Use `/setautoboss 1,2,3` primeiro.", parse_mode="Markdown")
                return
            await query.message.reply_text(f"🚀 *Iniciando AutoBoss na lista:* `{indices}`...", parse_mode="Markdown")
            self.auto_boss_instance = AutoBoss(self.bot.tab, bot=self.bot)
            if self.bot:
                self.bot.auto_boss_instance = self.auto_boss_instance
                if hasattr(self.bot, "touch_activity"):
                    self.bot.touch_activity()
            async def send_message(text):
                await self.send_hunt_msg(text)
            self.auto_boss_instance.on_message = send_message
            self.auto_boss_instance.on_finished = self.autoboss_finished
            self.bot.pause_hunt()
            try:
                success, message = await self.auto_boss_instance.start(indices)
                if not success:
                    if self.bot:
                        self.bot.auto_boss_instance = None
                    self.bot.resume_hunt()
                    self.auto_boss_instance = None
                    await query.message.reply_text(f"❌ Falha: {message}")
            except Exception as e:
                if self.bot:
                    self.bot.auto_boss_instance = None
                self.bot.resume_hunt()
                self.auto_boss_instance = None
                await query.message.reply_text(f"❌ Erro no AutoBoss: {e}")

        # === PAINEL DE CONFIGURAÇÕES (CFG) ===
        elif data == "btn_help":
            await query.message.reply_text(self.get_help_text(), parse_mode="Markdown")

        elif data in ["btn_config", "cfg_menu", "cfg_refresh"]:
            settings = load_settings()
            text = self.format_config_message(settings)
            try:
                await query.edit_message_text(text, reply_markup=self.get_config_keyboard(settings), parse_mode="Markdown")
            except Exception:
                await query.message.reply_text(text, reply_markup=self.get_config_keyboard(settings), parse_mode="Markdown")

        elif data == "cfg_toggle_sales":
            cur = get_setting("notify_sales", True)
            set_setting("notify_sales", not cur)
            settings = load_settings()
            await query.edit_message_text(self.format_config_message(settings), reply_markup=self.get_config_keyboard(settings), parse_mode="Markdown")

        elif data == "cfg_toggle_tasks":
            cur = get_setting("notify_tasks", True)
            set_setting("notify_tasks", not cur)
            settings = load_settings()
            await query.edit_message_text(self.format_config_message(settings), reply_markup=self.get_config_keyboard(settings), parse_mode="Markdown")

        elif data == "cfg_toggle_auto_missions":
            cur = get_setting("auto_missions_after_boss", True)
            set_setting("auto_missions_after_boss", not cur)
            settings = load_settings()
            await query.edit_message_text(self.format_config_message(settings), reply_markup=self.get_config_keyboard(settings), parse_mode="Markdown")

        elif data == "cfg_toggle_arvore":
            cur = get_setting("auto_tree_enabled", True)
            set_setting("auto_tree_enabled", not cur)
            settings = load_settings()
            await query.edit_message_text(self.format_config_message(settings), reply_markup=self.get_config_keyboard(settings), parse_mode="Markdown")

        elif data == "cfg_toggle_codex":
            cur = get_setting("codex_focus_enabled", False)
            set_setting("codex_focus_enabled", not cur)
            if not cur:
                async with self.action_lock:
                    self.bot.pause_hunt()
                    try:
                        res = await check_and_advance_codex_focus(self.bot.tab, on_message=self.bot.on_message)
                        await self._report_codex_result(res, query.message.reply_text)
                    except Exception as e:
                        print(f"Erro ao avançar foco do Codex no cfg: {e}")
                    finally:
                        self.bot.resume_hunt()
            else:
                set_setting("codex_focus_hunt", None)
            settings = load_settings()
            await query.edit_message_text(self.format_config_message(settings), reply_markup=self.get_config_keyboard(settings), parse_mode="Markdown")

        elif data == "cfg_menu_treino":
            keyboard = [
                [
                    InlineKeyboardButton("10%", callback_data="cfg_set_treino_10"),
                    InlineKeyboardButton("15%", callback_data="cfg_set_treino_15"),
                    InlineKeyboardButton("20%", callback_data="cfg_set_treino_20"),
                ],
                [
                    InlineKeyboardButton("25%", callback_data="cfg_set_treino_25"),
                    InlineKeyboardButton("30%", callback_data="cfg_set_treino_30"),
                    InlineKeyboardButton("🔙 Voltar", callback_data="btn_config"),
                ],
            ]
            await query.edit_message_text(
                "⚡ *Selecione o limite de stamina para ir ao treino:*\n_(O bot pausará a hunt e irá treinar quando a stamina atingir este valor)_",
                reply_markup=InlineKeyboardMarkup(keyboard),
                parse_mode="Markdown"
            )

        elif data.startswith("cfg_set_treino_"):
            val = int(data.split("_")[-1])
            set_setting("stamina_treino", val)
            settings = load_settings()
            await query.edit_message_text(
                f"✅ Limite de stamina para treino definido em *{val}%*!\n\n" + self.format_config_message(settings),
                reply_markup=self.get_config_keyboard(settings),
                parse_mode="Markdown"
            )

        elif data == "cfg_menu_retorno":
            keyboard = [
                [
                    InlineKeyboardButton("70%", callback_data="cfg_set_retorno_70"),
                    InlineKeyboardButton("80%", callback_data="cfg_set_retorno_80"),
                    InlineKeyboardButton("90%", callback_data="cfg_set_retorno_90"),
                    InlineKeyboardButton("100%", callback_data="cfg_set_retorno_100"),
                ],
                [
                    InlineKeyboardButton("🔙 Voltar", callback_data="btn_config"),
                ],
            ]
            await query.edit_message_text(
                "🔋 *Selecione o limite de stamina para retornar à hunt:*\n_(O bot sairá do treino e voltará à hunt quando regenerar até este valor)_",
                reply_markup=InlineKeyboardMarkup(keyboard),
                parse_mode="Markdown"
            )

        elif data.startswith("cfg_set_retorno_"):
            val = int(data.split("_")[-1])
            set_setting("stamina_retorno", val)
            settings = load_settings()
            await query.edit_message_text(
                f"✅ Stamina de retorno definida em *{val}%*!\n\n" + self.format_config_message(settings),
                reply_markup=self.get_config_keyboard(settings),
                parse_mode="Markdown"
            )

        elif data == "cfg_menu_tier":
            keyboard = [
                [
                    InlineKeyboardButton("Tier 3+", callback_data="cfg_set_tier_3"),
                    InlineKeyboardButton("Tier 4+", callback_data="cfg_set_tier_4"),
                    InlineKeyboardButton("Tier 5+", callback_data="cfg_set_tier_5"),
                ],
                [
                    InlineKeyboardButton("🔙 Voltar", callback_data="btn_config"),
                ],
            ]
            await query.edit_message_text(
                "📦 *Selecione o tier mínimo de itens para guardar no baú:*\n_(Itens com tier igual ou superior serão guardados antes de cada venda)_",
                reply_markup=InlineKeyboardMarkup(keyboard),
                parse_mode="Markdown"
            )

        elif data.startswith("cfg_set_tier_"):
            val = int(data.split("_")[-1])
            set_setting("min_tier_stash", val)
            self.bot.hunt_stats.min_tier_to_stash = val
            settings = load_settings()
            await query.edit_message_text(
                f"✅ Tier mínimo para baú definido em *Tier {val}+*!\n\n" + self.format_config_message(settings),
                reply_markup=self.get_config_keyboard(settings),
                parse_mode="Markdown"
            )

        elif data == "cfg_menu_attrs":
            settings = load_settings()
            current_attrs = settings.get("stash_attributes", [])
            current_str = ", ".join(current_attrs) if current_attrs else "Nenhum (salvando apenas por Tier)"

            def attr_btn(name, key):
                is_on = any(key == a for a in current_attrs)
                prefix = "🟢" if is_on else "⚪"
                return InlineKeyboardButton(f"{prefix} {name}", callback_data=f"cfg_toggle_attr_{key}")

            keyboard = [
                [
                    attr_btn("Exp", "exp"),
                    attr_btn("Onslaught", "onslaught"),
                ],
                [
                    attr_btn("Crit Chance", "crit chance"),
                    attr_btn("Crit Damage", "crit damage"),
                ],
                [
                    attr_btn("Life Leech", "life leech"),
                    attr_btn("Mana Leech", "mana leech"),
                ],
                [
                    attr_btn("Loot", "loot"),
                    attr_btn("Attack Speed", "attack speed"),
                ],
                [
                    InlineKeyboardButton("🧹 Limpar Todos", callback_data="cfg_clear_attrs"),
                    InlineKeyboardButton("🔙 Voltar", callback_data="btn_config"),
                ],
            ]
            msg = (
                "💎 *CONFIGURAÇÃO • ATRIBUTOS DE PROTEÇÃO (BACKPACK)*\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🛡️ *Atributos Ativos:* `{current_str}`\n\n"
                "_Itens com qualquer um destes atributos serão guardados na Backpack antes da venda, independente do Tier._\n\n"
                "Toque nos botões para ligar/desligar, ou digite `/setattrs <atributos>` para configurar livremente."
            )
            await query.edit_message_text(
                msg,
                reply_markup=InlineKeyboardMarkup(keyboard),
                parse_mode="Markdown"
            )

        elif data.startswith("cfg_toggle_attr_"):
            key = data.replace("cfg_toggle_attr_", "").strip().lower()
            settings = load_settings()
            current_attrs = list(settings.get("stash_attributes", []))
            if any(key == a for a in current_attrs):
                current_attrs = [a for a in current_attrs if a != key]
            else:
                current_attrs.append(key)
            set_setting("stash_attributes", current_attrs)

            settings = load_settings()
            current_str = ", ".join(current_attrs) if current_attrs else "Nenhum (salvando apenas por Tier)"

            def attr_btn(name, k):
                is_on = any(k == a for a in current_attrs)
                prefix = "🟢" if is_on else "⚪"
                return InlineKeyboardButton(f"{prefix} {name}", callback_data=f"cfg_toggle_attr_{k}")

            keyboard = [
                [
                    attr_btn("Exp", "exp"),
                    attr_btn("Onslaught", "onslaught"),
                ],
                [
                    attr_btn("Crit Chance", "crit chance"),
                    attr_btn("Crit Damage", "crit damage"),
                ],
                [
                    attr_btn("Life Leech", "life leech"),
                    attr_btn("Mana Leech", "mana leech"),
                ],
                [
                    attr_btn("Loot", "loot"),
                    attr_btn("Attack Speed", "attack speed"),
                ],
                [
                    InlineKeyboardButton("🧹 Limpar Todos", callback_data="cfg_clear_attrs"),
                    InlineKeyboardButton("🔙 Voltar", callback_data="btn_config"),
                ],
            ]
            msg = (
                "💎 *CONFIGURAÇÃO • ATRIBUTOS DE PROTEÇÃO (BACKPACK)*\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🛡️ *Atributos Ativos:* `{current_str}`\n\n"
                "_Itens com qualquer um destes atributos serão guardados na Backpack antes da venda, independente do Tier._\n\n"
                "Toque nos botões para ligar/desligar, ou digite `/setattrs <atributos>` para configurar livremente."
            )
            await query.edit_message_text(
                msg,
                reply_markup=InlineKeyboardMarkup(keyboard),
                parse_mode="Markdown"
            )

        elif data == "cfg_clear_attrs":
            set_setting("stash_attributes", [])
            settings = load_settings()
            await query.answer("🧹 Atributos limpos! O bot salvará apenas por Tier.", show_alert=True)
            await query.edit_message_text(
                self.format_config_message(settings),
                reply_markup=self.get_config_keyboard(settings),
                parse_mode="Markdown"
            )

        elif data == "cfg_menu_wd":
            keyboard = [
                [
                    InlineKeyboardButton("5 min", callback_data="cfg_set_wd_5"),
                    InlineKeyboardButton("10 min", callback_data="cfg_set_wd_10"),
                    InlineKeyboardButton("15 min", callback_data="cfg_set_wd_15"),
                    InlineKeyboardButton("20 min", callback_data="cfg_set_wd_20"),
                ],
                [
                    InlineKeyboardButton("🔙 Voltar", callback_data="btn_config"),
                ],
            ]
            await query.edit_message_text(
                "⏱️ *Selecione o tempo do Watchdog Antitravamento:*\n_(Se passar este tempo sem vendas/progresso durante a hunt, o bot forçará um refresh de recuperação)_",
                reply_markup=InlineKeyboardMarkup(keyboard),
                parse_mode="Markdown"
            )

        elif data.startswith("cfg_set_wd_"):
            val = int(data.split("_")[-1])
            set_setting("watchdog_minutes", val)
            settings = load_settings()
            await query.edit_message_text(
                f"✅ Watchdog Antitravamento definido em *{val} minutos*!\n\n" + self.format_config_message(settings),
                reply_markup=self.get_config_keyboard(settings),
                parse_mode="Markdown"
            )

    # ============================================================
    # HANDLERS: ROTINAS EXTRAS (DAILY & RESET)
    # ============================================================

    @authorized_only
    @require_bot_running
    async def daily(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if self.auto_boss_instance and self.auto_boss_instance.state.running:
            await update.message.reply_text("⚠️ O AutoBoss está em execução. Aguarde finalizar ou use /stopautoboss.")
            return

        if self.action_lock.locked():
            await update.message.reply_text("⏳ Há outra ação em andamento no jogo. Aguarde um instante.")
            return

        await update.message.reply_text("⏳ Verificando a Daily Reward...")

        async with self.action_lock:
            self.bot.pause_hunt()
            try:
                claimed = await collect_daily_reward(
                    self.bot.tab,
                    self.bot.on_message,
                    bot=self.bot,
                    action_lock=self.action_lock,
                )
                if not claimed:
                    await update.message.reply_text("⏳ A recompensa diária ainda não está disponível.")
            except Exception as e:
                await update.message.reply_text(f"❌ Erro ao coletar a daily: {e}")
            finally:
                self.bot.resume_hunt()

    @authorized_only
    @require_bot_running
    async def criarsala(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Atalho direto para criar sala de expedição ('Go 10' com o maior nível dinâmico)."""
        context.args = ["criar"] + (context.args or [])
        await self.expedicao(update, context)

    @authorized_only
    @require_bot_running
    async def setexpchar(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Define o personagem padrão para as runs de expedição."""
        context.args = ["char"] + (context.args or [])
        await self.expedicao(update, context)

    @authorized_only
    @require_bot_running
    async def expedicao(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if self.auto_boss_instance and self.auto_boss_instance.state.running:
            await update.message.reply_text("⚠️ O AutoBoss está em execução. Aguarde finalizar ou use /stopautoboss.")
            return

        if self.action_lock.locked():
            await update.message.reply_text("⏳ Há outra ação em andamento no jogo. Aguarde um instante.")
            return

        args = context.args or []
        subcmd = args[0].lower() if args else "status"

        if subcmd in ["char", "personagem", "setchar"]:
            if len(args) > 1:
                target_char = " ".join(args[1:]).strip()
                set_setting("expedition_default_character", target_char)
                await update.message.reply_text(
                    f"✅ Personagem padrão para expedição definido como: *{target_char}*",
                    parse_mode="Markdown",
                )
                return

            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    chars = await list_expedition_characters(self.bot.tab)
                finally:
                    self.bot.resume_hunt()

            def_char = get_setting("expedition_default_character", "")
            def_str = f"*{def_char}*" if def_char else "_Nenhum (usa o ativo no jogo)_"

            kb = []
            row = []
            for c in chars:
                voc = c.get("vocation", "")
                tip = c.get("tip", "")
                name_clean = tip.split("(")[0].strip() if tip else voc
                lbl = f"{voc} - {name_clean}"
                row.append(InlineKeyboardButton(lbl, callback_data=f"btn_set_expchar_{voc}"))
                if len(row) == 2:
                    kb.append(row)
                    row = []
            if row:
                kb.append(row)
            kb.append([InlineKeyboardButton("❌ Limpar Padrão", callback_data="btn_set_expchar_clear")])
            kb.append([InlineKeyboardButton("🔙 Voltar à Expedição", callback_data="btn_action_expedicao_status")])

            char_list_str = "\n".join([f"• `{c.get('vocation')}`: {c.get('tip', 'N/A')}" for c in chars]) or "Nenhum personagem encontrado."
            await update.message.reply_text(
                f"👤 *Configuração de Personagem da Expedição*\n\n"
                f"📌 *Padrão Atual:* {def_str}\n\n"
                f"📋 *Personagens Disponíveis:*\n{char_list_str}\n\n"
                f"Clique em um personagem abaixo para fixá-lo como o padrão nas runs:",
                reply_markup=InlineKeyboardMarkup(kb),
                parse_mode="Markdown",
            )
            return

        if subcmd in ["criar", "create", "start", "sala"]:
            room_name = args[1] if len(args) > 1 else "Go 10"
            auto_start = int(args[2]) if len(args) > 2 and args[2].isdigit() else 10
            target_level = int(args[3]) if len(args) > 3 and args[3].isdigit() else None

            await update.message.reply_text(
                f"⏳ Abrindo Salão e preparando sala *{room_name}* (Início auto: {auto_start} jogs, Nível: {'Maior Dinâmico' if target_level is None else target_level})...",
                parse_mode="Markdown",
            )

            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    res = await create_expedition_room(
                        self.bot.tab,
                        room_name=room_name,
                        auto_start=auto_start,
                        target_level=target_level,
                        action_lock=None,
                    )
                    if res.get("status") == "created":
                        lvl = res.get("level_selected")
                        char_used = res.get("character") or "Atual"
                        await update.message.reply_text(
                            f"✅ *Sala de Expedição Criada!*\n\n"
                            f"🏷️ *Nome:* `{res.get('room_name')}`\n"
                            f"👤 *Personagem:* {char_used}\n"
                            f"🏆 *Nível da Run:* `{lvl}` (Maior disponível analisado)\n"
                            f"👥 *Início Automático:* `{res.get('auto_start')} jogadores`\n"
                            f"📊 *Escada:* {res.get('ladder_label', 'N/A')}",
                            parse_mode="Markdown",
                        )
                    elif res.get("status") == "cooldown":
                        cd = res.get("cooldown_note", "Em cooldown.")
                        lvl = res.get("level_selected")
                        char_used = res.get("character") or "Atual"
                        await update.message.reply_text(
                            f"⏳ *Expedição em Cooldown*\n\n"
                            f"⚠️ A sala *{room_name}* foi configurada para *{char_used}* no nível *{lvl}*, mas o botão *Criar e entrar* está desabilitado:\n"
                            f"🕒 `{cd}`\n\n"
                            f"A run de hoje já foi utilizada ou está em espera até a meia-noite.",
                            parse_mode="Markdown",
                        )
                    else:
                        await update.message.reply_text(f"❌ Erro ao criar sala: {res.get('message', 'Erro desconhecido')}")
                except Exception as e:
                    await update.message.reply_text(f"❌ Erro na expedição: {e}")
                finally:
                    self.bot.resume_hunt()
            return

        if subcmd in ["salas", "rooms", "lista"]:
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    res = await list_expedition_rooms(self.bot.tab, only_fit=True)
                finally:
                    self.bot.resume_hunt()
            await self._render_expedition_rooms_menu(update, res, only_fit=True, edit=False)
            return

        if subcmd in ["entrar", "join"]:
            if len(args) < 2:
                await update.message.reply_text("Uso: `/expedicao entrar <nome da sala>`", parse_mode="Markdown")
                return
            room_name = " ".join(args[1:]).strip()
            await update.message.reply_text(f"⏳ Tentando entrar na sala *{room_name}*...", parse_mode="Markdown")
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    res = await join_expedition_room(self.bot.tab, room_name=room_name)
                finally:
                    self.bot.resume_hunt()
            if res.get("success"):
                await update.message.reply_text(f"✅ {res.get('message')}")
            else:
                await update.message.reply_text(f"⚠️ {res.get('message')}")
            return

        if subcmd in ["sair", "leave", "desfazer"]:
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    res = await leave_expedition_lobby(self.bot.tab)
                    if res.get("success"):
                        await update.message.reply_text(f"🚪 {res.get('message')}")
                    else:
                        await update.message.reply_text(f"⚠️ {res.get('message')}")
                except Exception as e:
                    await update.message.reply_text(f"❌ Erro ao sair da expedição: {e}")
                finally:
                    self.bot.resume_hunt()
            return

        # Abre o painel/menu da expedição
        await self.show_expedicao_menu(update, context)

    @authorized_only
    @require_bot_running
    async def reset(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if self.action_lock.locked():
            await update.message.reply_text("⏳ Há outra ação em andamento no jogo. Aguarde um instante.")
            return

        async with self.action_lock:
            try:
                await self._reset_hunt_analyzer()
                await self.reply_safe(
                    update,
                    "🔄 *Estatísticas do bot e Hunt Analyzer zerados com sucesso!*",
                    parse_mode="Markdown"
                )
            except Exception as e:
                await update.message.reply_text(f"❌ Erro ao resetar: {e}")

    # ============================================================
    # HANDLER: /PRINT (SCREENSHOT)
    # ============================================================

    @authorized_only
    @require_bot_running
    async def print_screen(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        msg = await update.message.reply_text("📸 Tirando print da tela, aguarde...")
        file_path = Path("print_baiak.png")

        try:
            if not self.bot.tab:
                await msg.edit_text("❌ A aba do jogo não está disponível no momento.")
                return

            await self.bot.tab.take_screenshot(str(file_path))

            with open(file_path, "rb") as photo:
                await update.message.reply_photo(photo=photo, caption="🖥️ Print da tela atual!")

            await msg.delete()
        except Exception as e:
            await msg.edit_text(f"❌ Erro ao capturar a tela: {e}")
        finally:
            # Garante que o arquivo temporário nunca fique acumulando no disco
            file_path.unlink(missing_ok=True)

    # ============================================================
    # HANDLERS: CONFIGURAÇÃO & AJUDA (/SETTIER & /HELP)
    # ============================================================

    @authorized_only
    @require_bot_running
    async def settier(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not context.args:
            current_tier = self.bot.hunt_stats.min_tier_to_stash
            await self.reply_safe(
                update,
                f"ℹ️ O Tier mínimo atual para proteção é: *{current_tier}*\n\n"
                "Para alterar, use: `/settier <numero>`\n"
                "Exemplo: `/settier 3` (protege Raros ou superior)",
                parse_mode="Markdown"
            )
            return

        try:
            new_tier = int(context.args[0])
            if new_tier < 0 or new_tier > 7:
                await update.message.reply_text("❌ Por favor, informe um Tier válido (de 0 a 7).")
                return

            self.bot.hunt_stats.min_tier_to_stash = new_tier
            set_setting("min_tier_stash", new_tier)
            await self.reply_safe(
                update,
                f"✅ *Proteção de Inventário Atualizada!*\n"
                f"O bot agora guardará itens de *Tier {new_tier} ou superior*.",
                parse_mode="Markdown"
            )
        except ValueError:
            await update.message.reply_text("❌ Por favor, digite apenas números. Ex: /settier 4")

    @authorized_only
    @require_bot_running
    async def setattrs(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Define atributos de raridade para guardar itens automaticamente no baú."""
        current_attrs = get_setting("stash_attributes", [])

        if not context.args:
            current_str = ", ".join(current_attrs) if current_attrs else "Nenhum (salvando apenas por Tier)"
            msg = (
                "💎 *CONFIGURAÇÃO • ATRIBUTOS DE ITENS PARA O BAÚ*\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🛡️ *Atributos Ativos:* `{current_str}`\n\n"
                "Quando configurado, qualquer item que possuir esses atributos será automaticamente "
                "enviado para o *Backpack* antes da venda, independente do Tier!\n\n"
                "📌 *Como usar:*\n"
                "• `/setattrs exp, onslaught` - Protege itens com Exp ou Onslaught\n"
                "• `/setattrs crit damage, life leech` - Protege atributos específicos\n"
                "• `/setattrs off` (ou `limpar`) - Desativa a proteção por atributo\n\n"
                "💡 *Atributos Populares:* `onslaught`, `exp`, `crit chance`, `crit damage`, "
                "`life leech`, `mana leech`, `loot`, `attack speed`, `spell damage`, `max hp`"
            )
            await self.reply_safe(update, msg, parse_mode="Markdown")
            return

        arg = " ".join(context.args).lower().strip()
        if arg in ["off", "0", "false", "nenhum", "limpar", "desativar", "reset"]:
            set_setting("stash_attributes", [])
            await self.reply_safe(update, "🛑 *Filtro de atributos desativado!* O bot voltará a guardar itens apenas pelo Tier mínimo.", parse_mode="Markdown")
            return

        raw_parts = [p.strip().lower() for p in arg.split(",") if p.strip()]
        new_attrs = []
        for p in raw_parts:
            if p not in new_attrs:
                new_attrs.append(p)

        set_setting("stash_attributes", new_attrs)
        await self.reply_safe(
            update,
            f"✅ *Atributos de proteção atualizados com sucesso!*\n\n"
            f"🛡️ *Atributos Protegidos:* `{', '.join(new_attrs)}`\n\n"
            f"_Qualquer item que possuir algum desses atributos será guardado na Backpack antes de cada venda!_",
            parse_mode="Markdown"
        )

    @authorized_only
    async def defaulthunt(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not context.args:
            current_default = self.bot.hunt_stats.default_hunt
            await update.message.reply_text(
                f"🎯 *Hunt Padrão Atual:* {current_default}\n\n"
                f"Para alterar, use: `/defaulthunt <nome da hunt>`\n"
                f"Exemplo: `/defaulthunt Infernal Demon`",
                parse_mode="Markdown"
            )
            return

        new_hunt = " ".join(context.args).strip()
        self.bot.hunt_stats.default_hunt = new_hunt
        set_setting("default_hunt", new_hunt)
        await update.message.reply_text(
            f"✅ *Hunt padrão alterada!*\n"
            f"O bot retornará para *{new_hunt}* após concluir o treino ou o Codex.",
            parse_mode="Markdown"
        )

    @authorized_only
    @require_bot_running
    async def recover(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Verifica e recupera a página, fechando telas de boas-vindas, recompensa offline e reconectando se necessário."""
        await update.message.reply_text("🔍 *Verificando estado da página, telas de boas-vindas e sessão...*", parse_mode="Markdown")

        async with self.action_lock:
            try:
                success, msg = await self.bot.trigger_recovery()
                if success:
                    await self.reply_safe(
                        update,
                        f"✅ *Rotina de Recuperação Executada!*\n{msg}",
                        parse_mode="Markdown",
                    )
                else:
                    await self.reply_safe(
                        update,
                        f"⚠️ *Aviso na Recuperação:*\n{msg}",
                        parse_mode="Markdown",
                    )
            except Exception as e:
                await update.message.reply_text(f"❌ Erro ao executar recuperação: {e}")

    @authorized_only
    async def reiniciar(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Força o recarregamento da página (/jogar) e reinicia a sessão do jogo."""
        if not self.bot.tab:
            await update.message.reply_text("❌ Navegador não iniciado.")
            return

        msg = await update.message.reply_text("🔄 *Recarregando a página do jogo e reiniciando a sessão...*", parse_mode="Markdown")
        async with self.action_lock:
            try:
                success, msg_rec = await self.bot.restart_page_session()
                if success:
                    await self.reply_safe(
                        update,
                        f"✅ *Página reiniciada com sucesso!*\n{msg_rec}",
                        parse_mode="Markdown",
                    )
                else:
                    await self.reply_safe(
                        update,
                        f"⚠️ *Aviso ao reiniciar página:*\n{msg_rec}",
                        parse_mode="Markdown",
                    )
            except Exception as e:
                await update.message.reply_text(f"❌ Erro ao reiniciar página: {e}")

    # ============================================================
    # EVENTOS E OVERLAYS
    # ============================================================
    @authorized_only
    async def eventos(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self.show_eventos_menu(update, context)

    @authorized_only
    async def overlays(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self.show_eventos_menu(update, context)

    # ============================================================
    # MÉTODOS AUXILIARES: TECLADOS INLINE & CONFIGURAÇÕES
    # ============================================================

    # ============================================================
    # TWITCH CHAT (recompensa de Streaming Coin)
    # ============================================================
    @authorized_only
    @require_bot_running
    async def twitch(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        args = context.args if context.args else []
        sub = (args[0].lower() if args else "status")
        if sub in ("start", "iniciar", "on"):
            await update.message.reply_text("Iniciando chat da Twitch...", parse_mode="Markdown")
            async with self.action_lock:
                ok, msg = await self.bot.start_twitch(on_message=self.send_hunt_msg)
                if ok:
                    await self.reply_safe(update, "OK " + msg, parse_mode="Markdown")
                else:
                    await self.reply_safe(update, "AVISO " + msg, parse_mode="Markdown")
        elif sub in ("stop", "parar", "off"):
            async with self.action_lock:
                ok, msg = await self.bot.stop_twitch(on_message=self.send_hunt_msg)
                if ok:
                    await self.reply_safe(update, "OK " + msg, parse_mode="Markdown")
                else:
                    await self.reply_safe(update, "AVISO " + msg, parse_mode="Markdown")
        elif sub in ("check", "verificar", "status"):
            from baiaidle.twitch import (
                format_twitch_status,
                get_current_channel,
                get_current_nick,
                is_twitch_chat_running,
            )
            await update.message.reply_text("Verificando a contagem no jogo...")
            async with self.action_lock:
                ok, msg = await self.bot.check_twitch_status()
            running = is_twitch_chat_running()
            texto = (
                "Twitch\n"
                f"Chat: {'Rodando' if running else 'Parado'}\n"
                f"Canal: {self._md(get_current_channel() or 'automatico')}\n"
                f"Conta: {self._md(get_current_nick() or '-')}\n\n"
                f"{self._md(msg)}"
            )
            await self.reply_safe(update, texto)
        elif sub in ("loja", "shop", "store"):
            from baiaidle.twitch import format_twitch_shop, get_twitch_shop
            await update.message.reply_text("Consultando a Loja da Twitch no jogo...")
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    shop = await get_twitch_shop(self.bot.tab)
                    texto = format_twitch_shop(shop)
                except Exception as e:
                    texto = f"Loja da Twitch: erro ao ler a loja ({e})."
                finally:
                    self.bot.resume_hunt()
            await self.reply_safe(update, texto)
        else:
            from baiaidle.twitch import (
                format_twitch_status,
                get_current_channel,
                get_current_nick,
                get_last_error,
                is_twitch_chat_running,
            )
            running = is_twitch_chat_running()
            channel = get_current_channel()
            nick = get_current_nick()
            status = "Rodando" if running else "Parado"
            ch = self._md(channel or "automatico")
            conta = self._md(nick or "-")
            erro = get_last_error()
            texto = (
                "Twitch Chat\n"
                f"Status: {status}\n"
                f"Canal: {ch}\n"
                f"Conta: {conta}\n"
            )
            if self.bot.twitch_status:
                texto += "\n" + self._md(format_twitch_status(self.bot.twitch_status)) + "\n"
            else:
                texto += (
                    "\nContagem: aguardando a primeira verificacao (a cada 5 min)."
                    "\nUse /twitch check para ver agora.\n"
                )
            if erro and not running:
                texto += f"Ultimo erro: {self._md(erro)}\n"
            texto += "\nUso: /twitch check | /twitch start | /twitch stop"
            await self.reply_safe(update, texto)

    def get_persistent_reply_keyboard(self) -> ReplyKeyboardMarkup:
        """Retorna o teclado fixo na barra inferior do Telegram para navegação rápida."""
        keyboard = [
            ["🎛️ Menu Principal", "📊 Status"],
            ["🗺️ Hunts", "🎯 Missões"],
            ["⚔️ Expedição", "🧘‍♂️ Treino / Casa"],
            ["🎉 Eventos", "📺 Twitch"],
            ["⚙️ Configurações", "❓ Ajuda"],
        ]
        return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

    async def get_system_overview(self) -> dict:
        """Captura os dados consolidados do bot, personagem e jogo em tempo real."""
        current_hunt = "Desconhecida"
        stamina_pct = "N/D"
        stamina_time = ""
        gold_hud = "0"
        if self.bot.tab:
            try:
                current_hunt = await get_current_hunt_with_tier(self.bot.tab)
                hud = await get_hud_data(self.bot.tab)
                stamina_pct = hud.get("stamina_pct", "") or "N/D"
                stamina_time = hud.get("stamina_time", "")
                gold_hud = hud.get("gold", "0")
            except Exception:
                pass

        default_hunt = getattr(self.bot.hunt_stats, "default_hunt", None) or "Infernal Demon"

        is_in_exp = False
        exp_info = {}
        if self.bot.tab:
            try:
                exp_info = await get_expedition_run_info(self.bot.tab)
                is_in_exp = bool(exp_info.get("in_expedition"))
            except Exception:
                pass

        is_train, train_type = is_training_location(current_hunt)
        is_in_training = getattr(self.bot.hunt_stats, "is_in_training", False) or is_train

        if not self.bot.is_running():
            status_bot = "🔴 Parado"
            mode_str = "Offline"
        elif getattr(self.bot.hunt_stats, "is_in_expedition", False) or is_in_exp:
            status_bot = "⚔️ Expedição"
            mode_str = exp_info.get("phase_text") or "Em run de Expedição (rotinas pausadas)"
        elif self.auto_boss_instance and self.auto_boss_instance.state.running:
            status_bot = "⚔️ AutoBoss"
            mode_str = f"Boss #{self.auto_boss_instance.state.current_index}"
        elif not self.bot.is_hunt_running():
            status_bot = "⏸️ Pausado"
            mode_str = "Vendas em pausa"
        elif is_in_training:
            if train_type == "casa":
                status_bot = "🏠 Casa"
                mode_str = "Treinando em Casa"
            else:
                status_bot = "🧘‍♂️ Treino"
                mode_str = "Treino Online"
        else:
            status_bot = "🟢 Ativo"
            mode_str = "🏹 Caçando"

        total_gold = self.bot.hunt_stats.total_gold
        sales = self.bot.hunt_stats.sales
        gold_ph = int(self.bot.hunt_stats.gold_per_hour())

        return {
            "status_bot": status_bot,
            "mode_str": mode_str,
            "current_hunt": current_hunt,
            "default_hunt": default_hunt,
            "stamina_pct": stamina_pct,
            "stamina_time": stamina_time,
            "gold_hud": gold_hud,
            "total_gold": total_gold,
            "sales": sales,
            "gold_ph": gold_ph,
        }

    async def show_or_edit_menu(self, update: Update, text: str, reply_markup: InlineKeyboardMarkup):
        """Transição fluida entre telas: edita mensagem inline se callback, ou envia mensagem nova."""
        query = update.callback_query
        if query:
            try:
                await query.answer()
            except Exception:
                pass
            try:
                await query.edit_message_text(text, reply_markup=reply_markup, parse_mode="Markdown")
                return
            except Exception:
                pass
            if query.message:
                try:
                    await query.message.reply_text(text, reply_markup=reply_markup, parse_mode="Markdown")
                    return
                except Exception:
                    await query.message.reply_text(text, reply_markup=reply_markup)
                    return

        if update.message:
            try:
                await update.message.reply_text(text, reply_markup=reply_markup, parse_mode="Markdown")
            except Exception:
                await update.message.reply_text(text, reply_markup=reply_markup)

    def get_quick_action_keyboard(self) -> InlineKeyboardMarkup:
        """Retorna o teclado inline do Painel Principal com os módulos do sistema."""
        keyboard = [
            [
                InlineKeyboardButton("🗺️ Hunts & Caça", callback_data="sub_hunts"),
                InlineKeyboardButton("🎯 Missões & Passe", callback_data="sub_missoes"),
            ],
            [
                InlineKeyboardButton("⚔️ Expedição", callback_data="sub_expedicao"),
                InlineKeyboardButton("📖 Auto Codex", callback_data="sub_codex"),
            ],
            [
                InlineKeyboardButton("⚔️ AutoBoss", callback_data="sub_autoboss"),
                InlineKeyboardButton("👥 Party & Status", callback_data="sub_party"),
            ],
            [
                InlineKeyboardButton("🧘‍♂️ Treino & Stamina", callback_data="sub_treino"),
                InlineKeyboardButton("⚙️ Configurações", callback_data="btn_config"),
            ],
            [
                InlineKeyboardButton("⚡ Ações Rápidas", callback_data="sub_acoes"),
                InlineKeyboardButton("📺 Twitch", callback_data="sub_twitch"),
            ],
            [
                InlineKeyboardButton("🎉 Eventos & Overlays", callback_data="sub_eventos"),
                InlineKeyboardButton("🏛️ Ruínas", callback_data="sub_ruinas"),
            ],
            [
                InlineKeyboardButton("⚔️ Arena PvP", callback_data="sub_arena"),
                InlineKeyboardButton("⚡ Ações Rápidas", callback_data="sub_acoes"),
            ],
            [
                InlineKeyboardButton("🔄 Atualizar Painel", callback_data="btn_menu"),
                InlineKeyboardButton("❓ Ajuda", callback_data="btn_help"),
            ],
        ]
        return InlineKeyboardMarkup(keyboard)

    async def show_main_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE = None):
        """Renderiza o Painel Principal com visual de Sistema Operacional."""
        info = await self.get_system_overview()
        stam_desc = f"{info['stamina_pct']}" + (f" ({info['stamina_time']})" if info['stamina_time'] else "")
        text = (
            "🎛️ *BAIAK IDLE OS • PAINEL PRINCIPAL*\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🤖 *Status:* {info['status_bot']} ({info['mode_str']})\n"
            f"📍 *Local:* `{info['current_hunt']}`\n"
            f"⚡ *Stamina:* `{stam_desc}`\n"
            f"💰 *Sessão:* `{format_number(info['total_gold'])} gold` ({info['sales']} vendas · {format_number(info['gold_ph'])}/h)\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "_Selecione um módulo do sistema abaixo:_"
        )
        await self.show_or_edit_menu(update, text, self.get_quick_action_keyboard())

    async def show_hunts_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE = None):
        """Submenu: Hunts, Combate e Mudança de Destino."""
        info = await self.get_system_overview()
        is_hunting = self.bot.is_hunt_running()
        pause_label = "⏸️ Pausar Hunt" if is_hunting else "▶️ Retomar Hunt"

        text = (
            "🗺️ *SISTEMA • HUNTS & COMBATE*\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📍 *Hunt Atual:* `{info['current_hunt']}`\n"
            f"🎯 *Hunt Padrão (Pós-Treino):* `{info['default_hunt']}`\n"
            f"⚔️ *AutoBoss:* {'Em andamento' if self.auto_boss_instance and self.auto_boss_instance.state.running else 'Inativo'}\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "_Gerencie mapas de caça e combate:_"
        )
        keyboard = [
            [
                InlineKeyboardButton("📋 Ver Hunts Disponíveis", callback_data="btn_hunts"),
                InlineKeyboardButton("📌 Mudar Hunt Padrão", callback_data="sub_defaulthunt"),
            ],
            [
                InlineKeyboardButton("⚔️ Painel AutoBoss", callback_data="sub_autoboss"),
                InlineKeyboardButton(pause_label, callback_data="btn_pause_toggle"),
            ],
            [
                InlineKeyboardButton("🔙 Menu Principal", callback_data="btn_menu"),
                InlineKeyboardButton("🔄 Atualizar", callback_data="sub_hunts"),
            ],
        ]
        await self.show_or_edit_menu(update, text, InlineKeyboardMarkup(keyboard))

    async def _send_hunts_tier_menu(self, update: Update, hunts_data: list, current: str, edit: bool = False):
        """Exibe seleção de dificuldade (Normal, Nightmare, Hell) com contagem de hunts desbloqueadas."""
        counts = {"normal": 0, "nm": 0, "hl": 0}
        for h in hunts_data or []:
            t = normalize_tier(h.get("tier"))
            counts[t] = counts.get(t, 0) + 1

        text = (
            "🗺️ *HUNTS DISPONÍVEIS POR DIFICULDADE*\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📍 *Atual:* `{current}`\n\n"
            f"🟢 *Normal:* `{counts['normal']}` hunts\n"
            f"🟣 *Nightmare:* `{counts['nm']}` desbloqueadas\n"
            f"🔥 *Hell:* `{counts['hl']}` desbloqueadas\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "_Escolha a dificuldade abaixo ou digite `/hunt <nome> [nightmare|hell]`:_"
        )
        keyboard = [
            [
                InlineKeyboardButton(f"🟢 Normal ({counts['normal']})", callback_data="hunts_tier_normal_0"),
                InlineKeyboardButton(f"🟣 Nightmare ({counts['nm']})", callback_data="hunts_tier_nm_0"),
            ],
            [
                InlineKeyboardButton(f"🔥 Hell ({counts['hl']})", callback_data="hunts_tier_hl_0"),
                InlineKeyboardButton("🔄 Atualizar Lista", callback_data="btn_hunts"),
            ],
            [
                InlineKeyboardButton("🔙 Voltar", callback_data="sub_hunts"),
            ],
        ]
        markup = InlineKeyboardMarkup(keyboard)
        if edit:
            await self.show_or_edit_menu(update, text, markup)
        elif update.callback_query and update.callback_query.message:
            await update.callback_query.message.reply_text(text, reply_markup=markup, parse_mode="Markdown")
        elif update.message:
            await update.message.reply_text(text, reply_markup=markup, parse_mode="Markdown")

    async def _send_hunts_tier_list(
        self,
        update: Update,
        hunts_data: list,
        current: str,
        tier_key: str,
        page: int = 0,
        edit: bool = False,
    ):
        """Exibe as hunts disponíveis (desbloqueadas) da dificuldade selecionada com paginação."""
        t_key = normalize_tier(tier_key)
        t_label = TIER_LABELS.get(t_key, "Normal")
        t_icon = {"normal": "🟢", "nm": "🟣", "hl": "🔥"}.get(t_key, "🗺️")
        tier_hunts = [h for h in (hunts_data or []) if normalize_tier(h.get("tier")) == t_key]

        per_page = 12
        total = len(tier_hunts)
        max_page = max(0, (total - 1) // per_page) if total else 0
        page = max(0, min(page, max_page))
        slice_hunts = tier_hunts[page * per_page:(page + 1) * per_page]

        lines = [
            f"{t_icon} *HUNTS • {t_label.upper()}* (Pág. {page + 1}/{max_page + 1})",
            f"📍 *Atual:* `{current}`\n",
        ]
        if not slice_hunts:
            lines.append("_Nenhuma hunt desbloqueada disponível nesta dificuldade._")
        else:
            for h in slice_hunts:
                lvl_str = f" `[lvl {h['level']}]`" if h.get("level") is not None else ""
                veil_str = f" · {h['veil']}" if h.get("veil") else ""
                lines.append(f"`{h['index']}` - {h['name']}{lvl_str}{veil_str}")
            lines.append("\n_Toque em uma hunt abaixo para ir caçar ou use `/hunt <número>`:_")

        keyboard = []
        for i in range(0, len(slice_hunts), 2):
            row = []
            for h in slice_hunts[i:i + 2]:
                lvl_b = f" ({h['level']})" if h.get("level") is not None else ""
                row.append(InlineKeyboardButton(f"{h['name']}{lvl_b}", callback_data=f"hunts_go_{h['index']}"))
            keyboard.append(row)

        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("⬅️ Anterior", callback_data=f"hunts_tier_{t_key}_{page - 1}"))
        if page < max_page:
            nav.append(InlineKeyboardButton("➡️ Próxima", callback_data=f"hunts_tier_{t_key}_{page + 1}"))
        if nav:
            keyboard.append(nav)

        keyboard.append([
            InlineKeyboardButton("🎚️ Dificuldades", callback_data="hunts_tiers_menu"),
            InlineKeyboardButton("🔄 Atualizar", callback_data="btn_hunts"),
        ])

        markup = InlineKeyboardMarkup(keyboard)
        text = "\n".join(lines)
        if edit:
            await self.show_or_edit_menu(update, text, markup)
        elif update.callback_query and update.callback_query.message:
            await update.callback_query.message.reply_text(text, reply_markup=markup, parse_mode="Markdown")
        elif update.message:
            await update.message.reply_text(text, reply_markup=markup, parse_mode="Markdown")

    # ============================================================
    # MENU RUÍNAS (MASMORRAS)
    # ============================================================

    async def show_ruinas_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE = None):
        """Submenu: Ruínas - visão geral da energia e escolha do grau."""
        ov = await read_ruinas_overview(self.bot.tab) if self.bot.tab else None

        if not ov:
            text = (
                "🏛️ *SISTEMA • RUÍNAS*\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                "⚠️ Não foi possível ler o menu das Ruínas agora.\n"
                "_Abra o jogo e tente novamente._"
            )
            keyboard = [
                [InlineKeyboardButton("🔄 Tentar de novo", callback_data="btn_ruinas")],
                [InlineKeyboardButton("🔙 Menu Principal", callback_data="btn_menu")],
            ]
            await self.show_or_edit_menu(update, text, InlineKeyboardMarkup(keyboard))
            return

        mult = ov.get("mult_atual") or 1
        custo = ov.get("custo_atual")
        cache = load_ruinas_cache()
        runs_total = sum(int(c.get("runs") or 0) for c in cache.values())

        text = (
            "🏛️ *SISTEMA • RUÍNAS*\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"⚡ *Energia:* `{ov.get('energia_atual')}/{ov.get('energia_max')}` "
            f"({ov.get('premio_big', '?')})\n"
            f"🎲 *Multiplicador atual:* `{mult}x` "
            f"(custo por run: `{custo}` de energia)\n"
            f"👤 *Personagem:* `{ov.get('personagem', '?')}`\n"
            f"🔁 *Runs feitas pelo bot:* `{runs_total}`\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "_Escolha o grau da masmorra:_"
        )
        keyboard = [
            [
                InlineKeyboardButton("🟢 Fácil", callback_data="ruinas_tier_facil"),
                InlineKeyboardButton("🟡 Médio", callback_data="ruinas_tier_medio"),
            ],
            [
                InlineKeyboardButton("🔴 Difícil", callback_data="ruinas_tier_dificil"),
                InlineKeyboardButton("⭐ Ir pela garantia", callback_data="ruinas_recommend"),
            ],
            [
                InlineKeyboardButton(f"🎲 {'2x' if mult == 1 else '1x'}", callback_data="ruinas_toggle_mult"),
                InlineKeyboardButton("🔄 Atualizar", callback_data="sub_ruinas"),
            ],
            [InlineKeyboardButton("🔙 Menu Principal", callback_data="btn_menu")],
        ]
        await self.show_or_edit_menu(update, text, InlineKeyboardMarkup(keyboard))

    async def show_arena_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE = None):
        """Submenu: Arena PvP - visão geral do elo, cargas e ações."""
        if not self.bot or not self.bot.tab:
            await self.show_or_edit_menu(
                update,
                "⚠️ O bot não está conectado ao jogo.",
                InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Menu Principal", callback_data="btn_menu")]]),
            )
            return

        ov = await read_arena_status(self.bot.tab) if self.bot.tab else None

        if not ov:
            text = (
                "⚔️ *SISTEMA • ARENA PvP*\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                "⚠️ Não foi possível ler o menu da Arena agora.\n"
                "_Abra o jogo e tente novamente._"
            )
            keyboard = [
                [InlineKeyboardButton("🔄 Tentar de novo", callback_data="btn_arena")],
                [InlineKeyboardButton("🔙 Menu Principal", callback_data="btn_menu")],
            ]
            await self.show_or_edit_menu(update, text, InlineKeyboardMarkup(keyboard))
            return

        mult = 2 if ov.get("has_charges") == False else 1
        text = (
            "⚔️ *SISTEMA • ARENA PvP*\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🏆 *Elo:* `{ov.get('elo', '?')}` ({ov.get('league', '?')})\n"
            f"📈 *Próxima liga:* {ov.get('next_league', '?')} "
            f"({ov.get('next_gap', 0)} pts · {ov.get('next_progress', 0)}%)\n"
            f"⚔️ *Vitórias/Derrotas/Empates:* `{ov.get('w', 0)} / {ov.get('d', 0)} / {ov.get('e', 0)}`\n"
            f"⚡ *Cargas:* {'✅ Disponível' if ov.get('has_charges') else '❌ Sem cargas'}\n"
            f"💰 *Comprar carga:* {ov.get('buy_price', '200kk')}\n"
            f"👥 *Desafiar amigo:* {'✅ VIP' if ov.get('can_friend_challenge') else '❌ Requer VIP'}\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "_Escolha uma ação:_"
        )
        keyboard = [
            [
                InlineKeyboardButton("⚔️ Lutar (Auto)", callback_data="arena_fight"),
                InlineKeyboardButton("👥 Desafiar Amigo (VIP)", callback_data="arena_friend"),
            ],
            [
                InlineKeyboardButton("💰 Comprar Carga", callback_data="arena_buy_charge"),
                InlineKeyboardButton("📜 Histórico", callback_data="arena_history"),
            ],
            [
                InlineKeyboardButton("🔄 Atualizar", callback_data="sub_arena"),
                InlineKeyboardButton("🔙 Menu Principal", callback_data="btn_menu"),
            ],
        ]
        await self.show_or_edit_menu(update, text, InlineKeyboardMarkup(keyboard))

    async def _send_ruinas_tier_list(self, update: Update, tier: str, edit: bool = True):
        """Lista as masmorras do grau escolhido com pity e barra de progresso."""
        tier_key = normalize_ruinas_tier(tier)
        label = ruinas_tier_label(tier_key)
        icon = {"facil": "🟢", "medio": "🟡", "dificil": "🔴"}.get(tier_key, "🏛️")

        ov = await read_ruinas_overview(self.bot.tab) or {}
        cards = await read_ruinas_cards(self.bot.tab, tier_key)
        record_ruinas_read({tier_key: cards})
        set_setting("ruinas_last_tier", tier_key)

        rec = recommend_ruinas_card(cards)
        custo = ov.get("custo_atual")

        lines = [
            f"{icon} *RUÍNAS • {label.upper()}*",
            f"⚡ `{ov.get('energia_atual')}/{ov.get('energia_max')}` · "
            f"custo `{custo}` ({ov.get('mult_atual', 1)}x)",
            "",
        ]
        if not cards:
            lines.append("_Nenhuma masmorra visível neste grau._")
        for c in cards:
            if c["is_locked"]:
                status = "🔒 Bloqueada"
            elif c["is_prox"]:
                status = "⏳ Degrau seguinte"
            elif not c["is_available"]:
                status = "⛔ Indisponível"
            else:
                status = "✅"
            lvl = f" `[{c['nivel_minimo']}]`" if c["nivel_minimo"] else ""
            bar = format_pity_bar(c["pity_atual"], c["pity_max"])
            faltam = f" · faltam {c['pity_faltam']}" if c["pity_faltam"] is not None else ""
            mark = " ⭐" if rec and rec.get("id") == c["id"] else ""
            lines.append(f"{status} *{c['nome']}*{lvl}{mark}")
            lines.append(f"   👑 {c['chefe']} · 🎯 `{c['pity_txt']}`{faltam}")
            lines.append(f"   {bar}")
            lines.append("")
        lines.append("_Toque em uma masmorra para ver detalhes e entrar:_")

        keyboard = []
        for i in range(0, len(cards), 2):
            row = []
            for c in cards[i:i + 2]:
                if not c["is_available"]:
                    continue
                pity = c["pity_txt"] or "-"
                row.append(InlineKeyboardButton(f"{c['nome'][:22]} ({pity})", callback_data=f"ruinas_card_{c['id']}"))
            if row:
                keyboard.append(row)

        keyboard.append([
            InlineKeyboardButton("🟢 Fácil", callback_data="ruinas_tier_facil"),
            InlineKeyboardButton("🟡 Médio", callback_data="ruinas_tier_medio"),
            InlineKeyboardButton("🔴 Difícil", callback_data="ruinas_tier_dificil"),
        ])
        keyboard.append([
            InlineKeyboardButton("⭐ Ir pela garantia", callback_data="ruinas_recommend"),
            InlineKeyboardButton("🏛️ Menu Ruínas", callback_data="sub_ruinas"),
        ])

        markup = InlineKeyboardMarkup(keyboard)
        if edit:
            await self.show_or_edit_menu(update, "\n".join(lines), markup)
        elif update.callback_query and update.callback_query.message:
            await update.callback_query.message.reply_text("\n".join(lines), reply_markup=markup, parse_mode="Markdown")
        elif update.message:
            await update.message.reply_text("\n".join(lines), reply_markup=markup, parse_mode="Markdown")

    async def _send_ruinas_confirm(self, update: Update, card: dict, tier_key: str):
        """Tela de confirmação da masmorra com toggle 1x/2x."""
        ov = await read_ruinas_overview(self.bot.tab) or {}
        mult = ov.get("mult_atual") or 1
        custo = ov.get("custo_atual")
        energia = ov.get("energia_atual") or 0
        saldo_txt = f"⚠️ Energia insuficiente ({energia} < {custo})" if custo and energia < custo else "✅ Energia suficiente"
        bar = format_pity_bar(card["pity_atual"], card["pity_max"])
        drops = [d.get("item") for d in card.get("drops", []) if d.get("item")]
        drops_txt = ", ".join(drops[:8]) if drops else "-"

        text = (
            f"⚔️ *CONFIRMAR ENTRADA*\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🏛️ *{card['nome']}* (`{card['id']}`)\n"
            f"👑 Chefe: `{card['chefe']}`\n"
            f"📊 Nível mínimo: `{card['nivel_minimo'] or '?'}`\n"
            f"🎯 Garantia: `{card['pity_txt']}` · faltam `{card['pity_faltam']}`\n"
            f"   {bar}\n"
            f"📦 Pool ({len(drops)} itens): {drops_txt}\n"
            f"⚡ Custo: `{custo}` · Disponível: `{energia}/{ov.get('energia_max')}` → {saldo_txt}\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🎲 Multiplicador: *{mult}x*\n"
            "_O multiplicador 2x conta 2 na garantia e custa o dobro de energia._"
        )
        keyboard = [
            [InlineKeyboardButton(f"🎲 {'2x' if mult == 1 else '1x'} ({'dobro' if mult == 1 else 'simples'})",
                                  callback_data=f"ruinas_confirm_mult_{card['id']}_{tier_key}")],
            [InlineKeyboardButton("🚀 ENTRAR NA RUÍNA", callback_data=f"ruinas_enter_{card['id']}_{tier_key}")],
            [InlineKeyboardButton("🔙 Voltar à lista", callback_data=f"ruinas_tier_{tier_key}")],
        ]
        await self.show_or_edit_menu(update, text, InlineKeyboardMarkup(keyboard))

    async def show_ruinas_confirm(self, update: Update, masmorra_id: str, tier: str):
        """Localiza a masmorra no grau indicado e mostra a confirmação."""
        tier_key = normalize_ruinas_tier(tier)
        cards = await read_ruinas_cards(self.bot.tab, tier_key)
        card = next((c for c in cards if c["id"] == masmorra_id), None)
        if card is None:
            for t in ("facil", "medio", "dificil"):
                cards = await read_ruinas_cards(self.bot.tab, t)
                card = next((c for c in cards if c["id"] == masmorra_id), None)
                if card:
                    tier_key = t
                    break
        if card is None:
            await self.show_or_edit_menu(
                update,
                f"❌ Ruína `{masmorra_id}` não encontrada no menu atual.",
                InlineKeyboardMarkup([[InlineKeyboardButton("🏛️ Menu Ruínas", callback_data="sub_ruinas")]]),
            )
            return
        await self._send_ruinas_confirm(update, card, tier_key)

    async def _handle_ruinas_recommend(self, update: Update, context: ContextTypes.DEFAULT_TYPE = None):
        """Sugere e abre a confirmação da masmorra mais próxima de garantir o item."""
        todos = []
        for tier in ("facil", "medio", "dificil"):
            cards = await read_ruinas_cards(self.bot.tab, tier)
            for c in cards:
                c["_tier"] = tier
            todos.extend(cards)
        record_ruinas_read({t: [c for c in todos if c.get("_tier") == t] for t in ("facil", "medio", "dificil")})

        rec = recommend_ruinas_card(todos)
        if not rec:
            await self.show_or_edit_menu(
                update,
                "ℹ️ Nenhuma masmorra disponível no momento (bloqueadas ou sem energia).",
                InlineKeyboardMarkup([[InlineKeyboardButton("🏛️ Menu Ruínas", callback_data="sub_ruinas")]]),
            )
            return
        await self._send_ruinas_confirm(update, rec, rec.get("_tier", "dificil"))

    async def _handle_ruinas_enter(self, update: Update, context: ContextTypes.DEFAULT_TYPE, data: str):
        """Entra na masmorra confirmada e monitora a run."""
        query = update.callback_query
        if self.auto_boss_instance and self.auto_boss_instance.state.running:
            await query.answer("⚠️ AutoBoss em execução.", show_alert=True)
            return
        if self.action_lock.locked():
            await query.answer("⏳ Há outra ação em andamento. Aguarde.", show_alert=True)
            return

        masmorra_id, tier = parse_ruinas_callback(data, "ruinas_enter_")

        ov = await read_ruinas_overview(self.bot.tab) or {}
        custo = ov.get("custo_atual")
        energia = ov.get("energia_atual") or 0
        if custo and energia < custo:
            await query.answer("Sem energia suficiente para esta run.", show_alert=True)
            await self.show_or_edit_menu(
                update,
                f"❌ *Energia insuficiente:* {energia}/{ov.get('energia_max')} · custo `{custo}`.\n"
                "_A energia das Ruínas enche 10 por hora._",
                InlineKeyboardMarkup([[InlineKeyboardButton("🏛️ Menu Ruínas", callback_data="sub_ruinas")]]),
            )
            return

        mult = ov.get("mult_atual") or 1
        async with self.action_lock:
            self.bot.pause_hunt()
            try:
                ok, msg = await enter_ruina(self.bot.tab, masmorra_id, mult)
                if not ok:
                    await close_ruinas_modal(self.bot.tab)
                    await query.message.reply_text(f"❌ {msg}")
                    return

                await close_ruinas_modal(self.bot.tab)
                record_ruinas_run(masmorra_id)
                await query.message.reply_text(
                    f"🚀 *Entrando na Ruína:* {msg} ({mult}x)\n"
                    f"⏳ Monitorando a run... avisarei ao concluir.",
                    parse_mode="Markdown",
                )

                resultado = await monitor_ruina_run(
                    self.bot.tab, msg, on_message=self.send_hunt_msg, timeout_min=25.0
                )

                if resultado.get("concluida"):
                    cards = await self._refresh_ruinas_after_run(masmorra_id)
                    if cards:
                        await query.message.reply_text(
                            f"🏛️ *Garantia atualizada ({masmorra_id}):* "
                            f"`{cards['pity_txt']}` · faltam `{cards['pity_faltam']}`",
                            parse_mode="Markdown",
                        )
                    target = await resolve_priority_hunt(self.bot.tab, getattr(self.bot, "hunt_stats", None))
                    await change_hunt(self.bot.tab, target)
                    await self.send_hunt_msg(f"🏹 Retornando caçada para: *{target}*")
                else:
                    await self.send_hunt_msg(
                        "⚠️ Run das Ruínas sem confirmação de conclusão. "
                        "Verifique a tela do jogo."
                    )
            except Exception as e:
                await query.message.reply_text(f"❌ Erro na run das Ruínas: {e}")
            finally:
                self.bot.resume_hunt()

    async def _refresh_ruinas_after_run(self, masmorra_id: str) -> dict | None:
        """Reabre o menu das Ruínas e devolve o card atualizado da masmorra."""
        try:
            if not await open_ruinas_menu(self.bot.tab):
                return None
            for tier in ("facil", "medio", "dificil"):
                cards = await read_ruinas_cards(self.bot.tab, tier)
                card = next((c for c in cards if c["id"] == masmorra_id), None)
                if card:
                    record_ruinas_read({tier: cards})
                    await close_ruinas_modal(self.bot.tab)
                    return card
            await close_ruinas_modal(self.bot.tab)
        except Exception:
            pass
        return None

    @authorized_only
    async def ruinas(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Comando /ruinas - abre o menu das Ruínas."""
        if not self.bot or not self.bot.tab:
            await update.message.reply_text("⚠️ O bot não está conectado ao jogo.")
            return
        await update.message.reply_text("⏳ Abrindo menu das Ruínas...")
        async with self.action_lock:
            try:
                if not await open_ruinas_menu(self.bot.tab):
                    await update.message.reply_text("❌ Não consegui abrir o menu das Ruínas.")
                    return
                await self.show_ruinas_menu(update, context)
                await close_ruinas_modal(self.bot.tab)
            except Exception as e:
                await update.message.reply_text(f"❌ Erro ao abrir Ruínas: {e}")

    @authorized_only
    async def arena(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Comando /arena - abre o menu da Arena PvP."""
        if not self.bot or not self.bot.tab:
            await update.message.reply_text("⚠️ O bot não está conectado ao jogo.")
            return
        await update.message.reply_text("⏳ Abrindo menu da Arena...")
        async with self.action_lock:
            try:
                if not await open_arena_tab(self.bot.tab):
                    await update.message.reply_text("❌ Não consegui abrir o menu da Arena.")
                    return
                await self.show_arena_menu(update, context)
                await close_arena_modal(self.bot.tab)
            except Exception as e:
                await update.message.reply_text(f"❌ Erro ao abrir Arena: {e}")

    async def show_missoes_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE = None):
        """Submenu: Missões, Passe de Batalha, Tasks e Invasões."""
        bp_data = await get_tracked_battlepass_progress(self.bot.tab) if self.bot.tab else None
        task_data = await get_tracked_task_progress(self.bot.tab) if self.bot.tab else None
        hw_data = await get_halloween_status(self.bot.tab) if self.bot.tab else None
        
        auto_m = get_setting("auto_missions_after_boss", True)
        auto_m_str = "🟢 Ativado" if auto_m else "🔴 Desativado"

        auto_hw = get_setting("auto_halloween_invasion", True)
        auto_hw_str = "🟢 Ativado" if auto_hw else "🔴 Desativado"

        bp_str = f"{bp_data['hunt_name']} ({bp_data['current']}/{bp_data['max']})" if bp_data else "Nenhum no HUD"
        task_str = f"{task_data['name']} ({task_data['current']}/{task_data['max']})" if task_data else "Nenhuma no HUD"

        if hw_data and hw_data.get("available"):
            if hw_data.get("is_dungeon"):
                hw_str = "⚔️ Na Caverna da Invasão"
            elif hw_data.get("quota_done"):
                q_txt = hw_data.get("quota_text", "100/100")
                hw_str = f"✅ Cota {q_txt} cumprida!"
            elif hw_data.get("can_enter"):
                closes = hw_data.get("closes_in")
                c_str = f" (Fecha em {closes})" if closes else ""
                hw_str = f"🔥 ABERTA AGORA!{c_str}"
            else:
                hw_str = f"Abre às {hw_data.get('next_time', 'N/D')} ({hw_data.get('goal', '')})"
        else:
            hw_str = "Indisponível no HUD"

        text = (
            "🎯 *SISTEMA • MISSÕES, EVENTOS & TASKS*\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🎟️ *Passe no HUD:* `{bp_str}`\n"
            f"🛡️ *Task da Guilda:* `{task_str}`\n"
            f"🎃 *Invasão Halloween:* `{hw_str}`\n"
            f"🚀 *Auto Missões (Pós-Boss):* {auto_m_str}\n"
            f"🎃 *Auto Invasão (Horários):* {auto_hw_str}\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "_Selecione uma rotina de tarefas:_"
        )
        keyboard = [
            [
                InlineKeyboardButton("🚀 Iniciar Auto Missões Agora", callback_data="btn_run_auto_missions"),
            ],
            [
                InlineKeyboardButton("🎃 Entrar na Invasão", callback_data="btn_action_halloween"),
                InlineKeyboardButton(f"🎃 Auto Invasão: {auto_hw_str}", callback_data="btn_toggle_auto_halloween"),
            ],
            [
                InlineKeyboardButton("🎟️ Gerenciar Passe", callback_data="btn_action_passe"),
                InlineKeyboardButton("🛡️ Tasks da Guilda", callback_data="btn_action_guild"),
            ],
            [
                InlineKeyboardButton(f"⚙️ Auto Missões: {auto_m_str}", callback_data="btn_toggle_auto_missions"),
            ],
            [
                InlineKeyboardButton("🎁 Coletar Daily", callback_data="btn_action_daily"),
                InlineKeyboardButton("⚔️ Expedição", callback_data="sub_expedicao"),
            ],
            [
                InlineKeyboardButton("📖 Painel do Codex", callback_data="sub_codex"),
                InlineKeyboardButton("🔙 Menu Principal", callback_data="btn_menu"),
            ],
            [
                InlineKeyboardButton("🔄 Atualizar", callback_data="sub_missoes"),
            ],
        ]
        await self.show_or_edit_menu(update, text, InlineKeyboardMarkup(keyboard))

    def format_codex_message(self, settings: dict) -> str:
        focus_enabled = settings.get("codex_focus_enabled", False)
        focus_attr = settings.get("codex_focus_attribute", "critDmg")
        attr_label = CODEX_ATTRIBUTES.get(focus_attr, focus_attr)
        current_focus_hunt = settings.get("codex_focus_hunt")
        status_icon = "🟢 Ativado" if focus_enabled else "🔴 Desativado"
        hunt_str = f"`{current_focus_hunt}`" if current_focus_hunt else "_Nenhum (selecionado automaticamente na fila)_"

        lines = [
            "📖 *SISTEMA • AUTO-COMPLETAR CODEX*",
            "━━━━━━━━━━━━━━━━━━━━━━━━━━",
            f"⚙️ *Modo Foco:* {status_icon}",
            f"🎯 *Atributo Alvo:* *{attr_label}* (`{focus_attr}`)",
            f"📍 *Hunt em Foco:* {hunt_str}",
            "━━━━━━━━━━━━━━━━━━━━━━━━━━",
            "_Priorização: o bot caça sempre a hunt mais próxima de completar (100%)._",
            "_Rotinas mantidas: pausa para AutoBoss, Treino, Tasks e Missões, retornando ao alvo em seguida._",
            "",
            "Comandos de texto:",
            "• `/codex on` - Ativa o foco automático",
            "• `/codex off` - Desativa o foco",
            "• `/codex foco <attr>` - Define atributo alvo (ex: critDmg, atkPct)",
            "• `/codex fila` - Lista as hunts na ordem de prioridade",
            "• `/codex entregar` - Entrega itens de drop pendentes",
        ]
        return "\n".join(lines)

    def get_codex_keyboard(self, settings: dict) -> InlineKeyboardMarkup:
        focus_enabled = settings.get("codex_focus_enabled", False)
        focus_attr = settings.get("codex_focus_attribute", "critDmg")
        toggle_label = "🔴 Desativar Foco" if focus_enabled else "🟢 Ativar Foco"

        attr_buttons_map = {
            "critDmg": "💥 Dano Crítico",
            "critChance": "🎯 Chance Crítica",
            "atkPct": "⚔️ Ataque %",
            "spellDmgPct": "✨ Dano Magia %",
            "spellHealPct": "🌿 Cura Magia %",
            "hpPct": "❤️ Vida %",
            "manaPct": "🧪 Mana %",
            "armorFlat": "🛡️ Armadura",
            "defFlat": "🥋 Defesa",
            "lifeLeech": "🩸 Roubo Vida",
            "manaLeech": "🔮 Roubo Mana",
            "absorbPct": "🔰 Resist. Elem",
            "elementDmgPct": "🔥 Dano Elem",
            "moveSpeed": "👟 Velocidade",
            "onslaught": "⚡ Onslaught",
        }

        keyboard = [
            [
                InlineKeyboardButton(toggle_label, callback_data="btn_codex_toggle"),
                InlineKeyboardButton("📋 Ver Fila & Progresso", callback_data="btn_codex_queue"),
            ],
            [
                InlineKeyboardButton(
                    "✅ 🌐 Todos os Atributos" if focus_attr == "all" else "🌐 Todos os Atributos",
                    callback_data="btn_codex_set_all",
                ),
            ],
        ]

        # Gera botões organizados de 2 em 2 com indicador ✅ no atributo ativo
        items = list(attr_buttons_map.items())
        for i in range(0, len(items), 2):
            row = []
            for k, label in items[i:i + 2]:
                btn_label = f"✅ {label}" if k == focus_attr else label
                row.append(InlineKeyboardButton(btn_label, callback_data=f"btn_codex_set_{k}"))
            keyboard.append(row)

        keyboard.extend([
            [
                InlineKeyboardButton("🎁 Entregar Itens Agora", callback_data="btn_codex_deliver"),
                InlineKeyboardButton("🔄 Atualizar", callback_data="sub_codex"),
            ],
            [
                InlineKeyboardButton("🔙 Menu Principal", callback_data="btn_menu"),
            ],
        ])
        return InlineKeyboardMarkup(keyboard)

    async def show_codex_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE = None):
        """Exibe o Painel Interativo de Auto-Completar do Codex."""
        settings = load_settings()
        text = self.format_codex_message(settings)
        await self.show_or_edit_menu(update, text, self.get_codex_keyboard(settings))

    async def show_treino_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE = None):
        """Submenu: Treino Online, Dummies e Stamina."""
        info = await self.get_system_overview()
        stam_desc = f"{info['stamina_pct']}" + (f" ({info['stamina_time']})" if info['stamina_time'] else "")
        text = (
            "🧘‍♂️ *SISTEMA • TREINO & RECUPERAÇÃO*\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"⚡ *Stamina Atual:* `{stam_desc}`\n"
            f"📍 *Local Atual:* `{info['current_hunt']}`\n"
            f"🎯 *Retorno Configurado:* `{info['default_hunt']}`\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "_Comandos rápidos de regeneração de stamina:_"
        )
        keyboard = [
            [
                InlineKeyboardButton("🧘‍♂️ Ir p/ Treino Online", callback_data="btn_treino"),
                InlineKeyboardButton("🏠 Ir p/ Dummies (Casa)", callback_data="btn_casa"),
            ],
            [
                InlineKeyboardButton("🏹 Forçar Retorno à Hunt", callback_data="btn_retornar_hunt"),
                InlineKeyboardButton("⚡ Configurar Limites", callback_data="cfg_menu_treino"),
            ],
            [
                InlineKeyboardButton("🔙 Menu Principal", callback_data="btn_menu"),
                InlineKeyboardButton("🔄 Atualizar", callback_data="sub_treino"),
            ],
        ]
        await self.show_or_edit_menu(update, text, InlineKeyboardMarkup(keyboard))

    async def show_party_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE = None):
        """Submenu: Party, Health, Prints e Diagnóstico."""
        info = await self.get_system_overview()
        text = (
            "👥 *SISTEMA • PARTY & DIAGNÓSTICO*\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📍 *Local:* `{info['current_hunt']}`\n"
            f"💰 *Gold Acumulado:* `{format_number(info['total_gold'])} gold`\n"
            f"⚖️ *Rendimento:* `{format_number(info['gold_ph'])} gold/h`\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "_Ferramentas de inspeção e sessão:_"
        )
        keyboard = [
            [
                InlineKeyboardButton("👥 Membros da Party", callback_data="btn_party"),
                InlineKeyboardButton("🌳 Árvore de Habilidades", callback_data="btn_arvore_status"),
            ],
            [
                InlineKeyboardButton("📊 Relatório de Status", callback_data="btn_status_detail"),
                InlineKeyboardButton("📸 Print da Tela (Screenshot)", callback_data="btn_print"),
            ],
            [
                InlineKeyboardButton("🔄 Recuperar / Limpar Popups", callback_data="btn_recuperar"),
                InlineKeyboardButton("🧹 Resetar Stats & Analyzer", callback_data="btn_reset_stats"),
            ],
            [
                InlineKeyboardButton("🔙 Menu Principal", callback_data="btn_menu"),
            ],
        ]
        await self.show_or_edit_menu(update, text, InlineKeyboardMarkup(keyboard))

    async def show_bossdiff_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE = None):
        """Submenu: Dificuldade dos bosses (padrão global e limpar regras)."""
        preset = load_autoboss_preset()
        diffs = preset.get("boss_difficulties", {})
        default_diff = preset.get("default_difficulty")

        def_str = f"`{default_diff}`" if default_diff is not None else "Padrão do jogo (a que vier)"
        if diffs:
            diff_items = [f"• Boss `{k}`: `{v}`" for k, v in list(diffs.items())[:6]]
            if len(diffs) > 6:
                diff_items.append(f"• _+{len(diffs) - 6} mais_")
            diffs_str = "\n".join(diff_items)
        else:
            diffs_str = "_Nenhuma regra específica — todos usam o padrão._"

        text = (
            "🎯 *SISTEMA • DIFICULDADE DOS BOSSES*\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🎛️ *Padrão Global:* {def_str}\n\n"
            f"📋 *Por Boss (específico):*\n{diffs_str}\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "_Escolha a dificuldade padrão que valerá para bosses sem regra própria._\n"
            "_Use /setbossdiff <boss> <valor> para ajustar um boss individual._"
        )

        keyboard = [
            [
                InlineKeyboardButton("1", callback_data="bossdiff_set_1"),
                InlineKeyboardButton("2", callback_data="bossdiff_set_2"),
                InlineKeyboardButton("3", callback_data="bossdiff_set_3"),
            ],
            [
                InlineKeyboardButton("4", callback_data="bossdiff_set_4"),
                InlineKeyboardButton("5", callback_data="bossdiff_set_5"),
                InlineKeyboardButton("6", callback_data="bossdiff_set_6"),
            ],
            [
                InlineKeyboardButton("🆙 Máxima", callback_data="bossdiff_set_max"),
                InlineKeyboardButton("🆗 Mínima", callback_data="bossdiff_set_min"),
            ],
            [
                InlineKeyboardButton("🔄 Padrão do Jogo", callback_data="bossdiff_set_padrao"),
            ],
            [
                InlineKeyboardButton("🧹 Limpar Tudo", callback_data="bossdiff_clear"),
            ],
            [
                InlineKeyboardButton("🔙 Menu AutoBoss", callback_data="sub_autoboss"),
                InlineKeyboardButton("🏠 Menu Principal", callback_data="btn_menu"),
            ],
        ]
        await self.show_or_edit_menu(update, text, InlineKeyboardMarkup(keyboard))

    async def show_autoboss_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE = None):
        """Submenu: Painel Completo de AutoBoss."""
        preset = load_autoboss_preset()
        indices = preset.get("boss_indices", [])
        enabled = preset.get("enabled", False)
        status_auto = "🟢 Ativado (00h)" if enabled else "🔴 Desativado"
        indices_str = ", ".join(map(str, indices)) if indices else "Nenhum configurado"
        is_running = self.auto_boss_instance and self.auto_boss_instance.state.running

        diffs = preset.get("boss_difficulties", {})
        default_diff = preset.get("default_difficulty")
        if diffs:
            diff_items = [f"{k}:{v}" for k, v in list(diffs.items())[:3]]
            if len(diffs) > 3:
                diff_items.append(f"+{len(diffs) - 3} mais")
            diffs_summary = ", ".join(diff_items)
        elif default_diff is not None:
            diffs_summary = f"Padrão: {default_diff}"
        else:
            diffs_summary = "Padrão do jogo"

        text = (
            "⚔️ *SISTEMA • PAINEL AUTOBOSS*\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🤖 *Status:* {'⚔️ Em Execução' if is_running else 'Inativo'}\n"
            f"📋 *Preset Salvo:* `{indices_str}`\n"
            f"🎯 *Dificuldades:* `{diffs_summary}`\n"
            f"⏰ *Agendamento 00h:* {status_auto}\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "_Controle de caça a bosses:_"
        )
        keyboard = [
            [
                InlineKeyboardButton("🚀 Iniciar AutoBoss", callback_data="btn_autoboss"),
                InlineKeyboardButton("⏹️ Parar AutoBoss", callback_data="btn_autoboss_stop"),
            ],
            [
                InlineKeyboardButton("⏰ Ligar às 00h (ON)", callback_data="btn_autoboss_on"),
                InlineKeyboardButton("🔕 Desligar 00h (OFF)", callback_data="btn_autoboss_off"),
            ],
            [
                InlineKeyboardButton("📋 Ver Bosses Disponíveis", callback_data="btn_bosses_list"),
                InlineKeyboardButton("🎯 Dificuldades", callback_data="sub_bossdiff"),
            ],
            [
                InlineKeyboardButton("🔙 Menu Principal", callback_data="btn_menu"),
            ],
        ]
        await self.show_or_edit_menu(update, text, InlineKeyboardMarkup(keyboard))

    async def show_acoes_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE = None):
        """Submenu: Ações Rápidas de 1-Toque."""
        is_hunting = self.bot.is_hunt_running()
        pause_label = "⏸️ Pausar" if is_hunting else "▶️ Retomar"
        text = (
            "⚡ *SISTEMA • AÇÕES RÁPIDAS (1-TOQUE)*\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "_Dispare comandos no jogo com 1 clique:_"
        )
        keyboard = [
            [
                InlineKeyboardButton("📸 Print", callback_data="btn_print"),
                InlineKeyboardButton("🔄 Recuperar", callback_data="btn_recuperar"),
            ],
            [
                InlineKeyboardButton("🧘‍♂️ Treino", callback_data="btn_treino"),
                InlineKeyboardButton("🏠 Casa", callback_data="btn_casa"),
            ],
            [
                InlineKeyboardButton("🎁 Daily", callback_data="btn_action_daily"),
                InlineKeyboardButton("⚔️ Expedição", callback_data="sub_expedicao"),
            ],
            [
                InlineKeyboardButton("🌳 Alocar Árvore", callback_data="btn_arvore_run"),
                InlineKeyboardButton(pause_label, callback_data="btn_pause_toggle"),
            ],
            [
                InlineKeyboardButton("🔙 Menu Principal", callback_data="btn_menu"),
            ],
        ]
        await self.show_or_edit_menu(update, text, InlineKeyboardMarkup(keyboard))

    async def show_defaulthunt_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE = None):
        """Submenu: Seleção de Hunt Padrão pós-treino."""
        info = await self.get_system_overview()
        text = (
            "📌 *SISTEMA • SELEÇÃO DE HUNT PADRÃO*\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🎯 *Hunt Padrão Atual:* `{info['default_hunt']}`\n"
            f"📍 *Hunt Atual do Personagem:* `{info['current_hunt']}`\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "_O bot retornará automaticamente para esta hunt pós-treino:_"
        )
        keyboard = [
            [
                InlineKeyboardButton("📍 Usar Hunt Atual como Padrão", callback_data="set_defhunt_current"),
            ],
            [
                InlineKeyboardButton("Infernal Demon", callback_data="set_defhunt_Infernal Demon"),
                InlineKeyboardButton("Amazon Camp", callback_data="set_defhunt_Amazon Camp"),
            ],
            [
                InlineKeyboardButton("Hydra", callback_data="set_defhunt_Hydra"),
                InlineKeyboardButton("Dragon Lord", callback_data="set_defhunt_Dragon Lord"),
            ],
            [
                InlineKeyboardButton("🔙 Voltar p/ Hunts", callback_data="sub_hunts"),
                InlineKeyboardButton("🏠 Menu Principal", callback_data="btn_menu"),
            ],
        ]
        await self.show_or_edit_menu(update, text, InlineKeyboardMarkup(keyboard))

    @asynccontextmanager
    async def _try_action_lock(self, timeout: float = 0.5):
        """
        Tenta pegar o lock de ações sem travar a leitura de painéis.
        Rende True quando conseguiu exclusividade, False se outra ação está ocupada.
        """
        acquired = False
        try:
            await asyncio.wait_for(self.action_lock.acquire(), timeout=timeout)
            acquired = True
        except (asyncio.TimeoutError, TimeoutError):
            acquired = False
        try:
            yield acquired
        finally:
            if acquired:
                self.action_lock.release()

    @staticmethod
    def _md(text: str) -> str:
        """Escapa os caracteres que quebrariam o Markdown do Telegram."""
        return (text or "").replace("*", "\\*").replace("_", "\\_").replace("`", "'")

    async def show_eventos_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE = None):
        """Submenu: Eventos ativos e overlays do jogo."""
        states = {}
        wb_details = None
        ocupado = False
        if self.bot.tab:
            async with self._try_action_lock() as free:
                ocupado = not free
                if free:
                    try:
                        from baiaidle.overlays import get_overlay_states, get_worldboss_overlay_details
                        states = await get_overlay_states(self.bot.tab)
                        if states.get("worldboss-overlay", {}).get("visible"):
                            wb_details = await get_worldboss_overlay_details(self.bot.tab)
                    except Exception:
                        states = {}

        from baiaidle.overlays import (
            get_event_text, has_active_event, OVERLAY_FRIENDLY_NAMES,
            get_worldboss_info, get_all_event_overlays,
        )

        if has_active_event(states):
            evento = self._md(get_event_text(states)).replace("\n", " ").strip()
            evento_txt = evento[:300] + ("..." if len(evento) > 300 else "")
        else:
            evento_txt = "Nenhum evento ativo."

        # Seções dedicadas para eventos de combate/eventos grandes
        wb_info = get_worldboss_info(states)
        eventos_grandes = get_all_event_overlays(states)

        wb_txt = ""
        if wb_details:
            extra_str = " · ".join(f"{self._md(k)}: {self._md(v)}" for k, v in (wb_details.get("extra") or {}).items())
            wb_txt = (
                f"\n👹 *World Boss:* *{self._md(wb_details.get('name') or 'Chefe do Mundo')}*"
                f" ({self._md(wb_details.get('hp_pct') or '?')})"
                + (f"\n   _{self._md(wb_details.get('sub'))}_" if wb_details.get("sub") else "")
                + (f"\n   {extra_str}" if extra_str else "")
            )
        elif wb_info:
            wb_txt = f"\n👹 *World Boss:* {self._md(wb_info.get('raw_text', '')).replace(chr(10), ' · ')[:180]}"

        eventos_grandes_txt = ""
        if eventos_grandes:
            linhas = []
            for ev in eventos_grandes:
                txt = self._md(ev["texto"]).replace("\n", " · ").strip()
                linhas.append(f"• *{ev['nome']}*: {txt[:200]}")
            eventos_grandes_txt = "\n".join(linhas)
        else:
            eventos_grandes_txt = "_Nenhum evento de combate ativo._"

        overlays_visiveis = [
            OVERLAY_FRIENDLY_NAMES.get(key, key)
            for key, info in states.items()
            if isinstance(info, dict) and info.get("visible")
        ]
        if overlays_visiveis:
            overlays_txt = "\n• " + "\n• ".join(overlays_visiveis)
        else:
            overlays_txt = "Nenhum overlay ativo."

        ocupado_txt = "⏳ *Outra ação em andamento — dados podem estar desatualizados.*\n" if ocupado else ""
        text = (
            "🎉 *SISTEMA • EVENTOS & OVERLAYS*\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🎊 *Evento:* {evento_txt}{wb_txt}\n\n"
            f"👹 *Eventos de Combate:*\n{eventos_grandes_txt}\n\n"
            f"🧩 *Overlays detectados:*\n{overlays_txt}\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{ocupado_txt}"
            "_O bot monitora automaticamente conexão perdida, fila e manutenção, reiniciando se necessário._\n"
            "_Você também pode forçar o reinício da página ou recuperar a sessão abaixo:_"
        )
        keyboard = [
            [
                InlineKeyboardButton("👹 Ver World Boss", callback_data="btn_worldboss_status"),
                InlineKeyboardButton("⚔️ Entrar no World Boss", callback_data="btn_worldboss_enter"),
            ],
            [
                InlineKeyboardButton("🎄 Evento de Natal (Renas)", callback_data="sub_natal"),
            ],
            [
                InlineKeyboardButton("🔄 Atualizar Status", callback_data="sub_eventos"),
                InlineKeyboardButton("♻️ Reiniciar Página / Jogo", callback_data="btn_restart_game"),
            ],
            [
                InlineKeyboardButton("🛠️ Limpar Popups / Avisos", callback_data="btn_recuperar"),
                InlineKeyboardButton("📺 Painel Twitch", callback_data="sub_twitch"),
            ],
            [
                InlineKeyboardButton("🔙 Menu Principal", callback_data="btn_menu"),
            ],
        ]
        await self.show_or_edit_menu(update, text, InlineKeyboardMarkup(keyboard))

    def _get_natal_manager(self):
        if self.natal_manager is None:
            from baiaidle.natal import NatalAutoManager
            self.natal_manager = NatalAutoManager(
                bot=self.bot,
                action_lock=self.action_lock,
                send_message=self.send_hunt_msg,
                interval_seconds=300,
            )
        return self.natal_manager

    async def show_natal_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE = None):
        """Submenu: Evento de Natal (status e auto-entrega das Renas)."""
        from baiaidle.natal import get_renas_status, format_renas_status
        mgr = self._get_natal_manager()
        status_data = {"ok": False, "error": "Navegador não conectado."}
        ocupado = False
        if self.bot.tab:
            async with self._try_action_lock() as free:
                ocupado = not free
                if free:
                    status_data = await get_renas_status(self.bot.tab, auto_open=True, close_after=True)
                else:
                    status_data = {"ok": False, "error": "Outra ação em andamento — tente atualizar."}

        auto_txt = f"🟢 LIGADA (a cada {mgr.interval_seconds // 60} min)" if mgr.running else "⚪ DESLIGADA"
        toggle_lbl = "⏹️ Parar Auto-Entrega" if mgr.running else "▶️ Ligar Auto-Entrega"
        body_txt = format_renas_status(status_data)
        text = (
            "🎄 *EVENTO DE NATAL • RENAS*\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🤖 *Auto-Natal (Renas + Trenó):* {auto_txt}\n"
            f"📦 *Entregas feitas:* {mgr.total_deliveries} · 🛷 *Rotas despachadas:* {mgr.total_dispatches}\n"
            f"🕒 *Última execução:* {self._md(mgr.last_run_msg)}\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{body_txt}\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "_Prêmios de estrela (.ss-premio.pode) não são resgatados automaticamente para evitar sobrescrever boosts ativos._"
        )
        keyboard = [
            [
                InlineKeyboardButton("🦌 Entregar Renas agora", callback_data="btn_natal_deliver"),
                InlineKeyboardButton(toggle_lbl, callback_data="btn_natal_toggle"),
            ],
            [
                InlineKeyboardButton("🛷 Trenó (rotas)", callback_data="sub_natal_treno"),
                InlineKeyboardButton("✨ Trilha do Espírito", callback_data="sub_natal_trilha"),
            ],
            [
                InlineKeyboardButton("🐉 Filhos do Dragão", callback_data="sub_natal_filhos"),
                InlineKeyboardButton("🔄 Atualizar", callback_data="sub_natal"),
            ],
            [
                InlineKeyboardButton("🔙 Eventos", callback_data="sub_eventos"),
            ],
        ]
        await self.show_or_edit_menu(update, text, InlineKeyboardMarkup(keyboard))

    async def show_natal_treno_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE = None):
        """Submenu: Trenó (rotas, eficiência em Espírito/h e despacho)."""
        from baiaidle.natal import get_treno_status, format_treno_status
        mgr = self._get_natal_manager()
        status_data = {"ok": False, "error": "Navegador não conectado."}
        if self.bot.tab:
            async with self._try_action_lock() as free:
                if free:
                    status_data = await get_treno_status(self.bot.tab, auto_open=True, close_after=True)
                else:
                    status_data = {"ok": False, "error": "Outra ação em andamento — tente atualizar."}

        body_txt = format_treno_status(status_data)
        best = status_data.get("best_route") or {}
        auto_txt = f"🟢 LIGADO (a cada {mgr.interval_seconds // 60} min)" if mgr.running else "⚪ DESLIGADO"
        text = (
            "🛷 *NATAL • TRENÓ — A GRANDE ENTREGA*\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🤖 *Auto-despacho (rota mais eficiente):* {auto_txt}\n"
            f"🛷 *Rotas despachadas:* {mgr.total_dispatches}\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{body_txt}\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "_Eficiência = Espírito/hora da rota. A Entrega Expressa (1 voo/dia) não é despachada automaticamente._"
        )
        keyboard = []
        if status_data.get("can_collect"):
            keyboard.append([
                InlineKeyboardButton(
                    "🛷 Recolher e despachar a rota mais eficiente",
                    callback_data="btn_natal_treno_dispatch",
                ),
            ])
        elif best:
            keyboard.append([
                InlineKeyboardButton(
                    f"🛷 Despachar {best.get('name')} (mais eficiente)",
                    callback_data="btn_natal_treno_dispatch",
                ),
            ])
        keyboard.append([
            InlineKeyboardButton("🔄 Atualizar", callback_data="sub_natal_treno"),
            InlineKeyboardButton("🔙 Natal", callback_data="sub_natal"),
        ])
        await self.show_or_edit_menu(update, text, InlineKeyboardMarkup(keyboard))

    async def show_natal_trilha_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE = None):
        """Submenu: Trilha do Espírito (status e resgate de marcos)."""
        from baiaidle.natal import get_trilha_status, format_trilha_status
        status_data = {"ok": False, "error": "Navegador não conectado."}
        if self.bot.tab:
            async with self._try_action_lock() as free:
                if free:
                    status_data = await get_trilha_status(self.bot.tab, auto_open=True, close_after=True)
                else:
                    status_data = {"ok": False, "error": "Outra ação em andamento — tente atualizar."}

        body_txt = format_trilha_status(status_data)
        ready_count = sum(1 for s in status_data.get("steps", []) if s.get("can_claim"))
        text = (
            "✨ *NATAL • TRILHA DO ESPÍRITO*\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{body_txt}\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━"
        )
        keyboard = []
        if ready_count > 0:
            keyboard.append([
                InlineKeyboardButton(f"🎁 Resgatar {ready_count} Prêmio(s)", callback_data="btn_natal_trilha_claim"),
            ])
        keyboard.append([
            InlineKeyboardButton("🔄 Atualizar", callback_data="sub_natal_trilha"),
            InlineKeyboardButton("🔙 Natal", callback_data="sub_natal"),
        ])
        await self.show_or_edit_menu(update, text, InlineKeyboardMarkup(keyboard))

    async def show_natal_filhos_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE = None):
        """Submenu: Filhos do Dragão (status e iniciar boss do dia)."""
        from baiaidle.natal import get_filhos_status, format_filhos_status
        status_data = {"ok": False, "error": "Navegador não conectado."}
        if self.bot.tab:
            async with self._try_action_lock() as free:
                if free:
                    status_data = await get_filhos_status(self.bot.tab, auto_open=True, close_after=True)
                else:
                    status_data = {"ok": False, "error": "Outra ação em andamento — tente atualizar."}

        body_txt = format_filhos_status(status_data)
        current = next((f for f in status_data.get("fases", []) if f.get("state") == "current"), None)
        text = (
            "🐉 *NATAL • FILHOS DO DRAGÃO*\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{body_txt}\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━"
        )
        keyboard = []
        if current and current.get("can_fight"):
            keyboard.append([
                InlineKeyboardButton(f"⚔️ Enfrentar {current.get('name')}", callback_data="btn_natal_filho_fight"),
            ])
        keyboard.append([
            InlineKeyboardButton("🔄 Atualizar", callback_data="sub_natal_filhos"),
            InlineKeyboardButton("🔙 Natal", callback_data="sub_natal"),
        ])
        await self.show_or_edit_menu(update, text, InlineKeyboardMarkup(keyboard))

    async def show_twitch_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE = None):
        """Submenu: Chat e verificador da contagem da Twitch."""
        from baiaidle.twitch import (
            format_twitch_status,
            get_current_channel,
            get_current_nick,
            is_twitch_chat_running,
        )

        running = is_twitch_chat_running()
        canal = get_current_channel() or "automático"
        conta = get_current_nick() or "-"

        if self.bot.twitch_status:
            contagem = self._md(format_twitch_status(self.bot.twitch_status))
        else:
            contagem = "Contagem: aguardando a primeira verificação (a cada 5 min)."

        text = (
            "📺 *SISTEMA • TWITCH STREAMING COIN*\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"💬 *Chat:* {'🟢 Rodando' if running else '🔴 Parado'}\n"
            f"📡 *Canal:* `{self._md(canal)}`\n"
            f"👤 *Conta:* `{self._md(conta)}`\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{contagem}\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "_O verificador confere a contagem a cada 5 min e avisa aqui._"
        )
        keyboard = [
            [
                InlineKeyboardButton("▶️ Iniciar Chat", callback_data="btn_twitch_start"),
                InlineKeyboardButton("⏹️ Parar Chat", callback_data="btn_twitch_stop"),
            ],
            [
                InlineKeyboardButton("🔍 Verificar Contagem Agora", callback_data="btn_twitch_check"),
                InlineKeyboardButton("🛒 Ver Loja da Twitch", callback_data="btn_twitch_shop"),
            ],
            [
                InlineKeyboardButton("🔄 Atualizar", callback_data="sub_twitch"),
                InlineKeyboardButton("🔙 Menu Principal", callback_data="btn_menu"),
            ],
        ]
        await self.show_or_edit_menu(update, text, InlineKeyboardMarkup(keyboard))

    async def _read_twitch_shop_safe(self) -> dict:
        """Lê a Loja da Twitch com a caçada pausada. Somente leitura."""
        from baiaidle.twitch import get_twitch_shop

        if not self.bot.tab:
            return {"found": False}
        try:
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    return await get_twitch_shop(self.bot.tab) or {"found": False}
                finally:
                    self.bot.resume_hunt()
        except Exception:
            return {"found": False}

    @staticmethod
    def _tw_button(text: str, limit: int = 60) -> str:
        """Encurta o texto para caber no limite de botão do Telegram."""
        text = (text or "").strip()
        return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"

    async def show_twitch_shop(self, update: Update, context: ContextTypes.DEFAULT_TYPE = None):
        """Monta a Loja da Twitch no Telegram (visualização; compra exige confirmação)."""
        from baiaidle.twitch import (
            format_twitch_shop,
            offer_purchase_state as twitch_offer_purchase_state,
            parse_shop_balance,
        )

        shop = await self._read_twitch_shop_safe()
        self._last_twitch_shop = shop or {}

        lines = [
            "🛒 *LOJA DA TWITCH*",
            "━━━━━━━━━━━━━━━━━━━━━━━━━━",
            self._md(format_twitch_shop(shop)),
            "━━━━━━━━━━━━━━━━━━━━━━━━━━",
            "_Escolha um item para conferir. Nada é comprado sem o seu OK._",
        ]

        balance = parse_shop_balance((shop or {}).get("balance"))

        keyboard = []
        for index, offer in enumerate((shop or {}).get("offers") or []):
            if not isinstance(offer, dict):
                continue

            name = (offer.get("name") or "Oferta").strip()
            price = (offer.get("price") or "").strip()
            state = twitch_offer_purchase_state(offer, balance)
            offer["state"] = state

            if state["available"]:
                label = f"🛒 {name}" + (f" · {price} SC" if price else "")
                if state["reason"] == "loading":
                    label += " · conferir"
            else:
                label = f"⛔ {name} · {state['label']}"

            keyboard.append([
                InlineKeyboardButton(
                    self._tw_button(label), callback_data=f"twshop_buy_{index}"
                )
            ])

        keyboard.append([
            InlineKeyboardButton("🔄 Atualizar Loja", callback_data="btn_twitch_shop"),
        ])
        keyboard.append([
            InlineKeyboardButton("🔙 Painel Twitch", callback_data="sub_twitch"),
            InlineKeyboardButton("🏠 Menu Principal", callback_data="btn_menu"),
        ])
        await self.show_or_edit_menu(update, "\n".join(lines), InlineKeyboardMarkup(keyboard))

    async def show_twitch_shop_confirm(self, update: Update, context: ContextTypes.DEFAULT_TYPE,
                                       token: str):
        """Etapa 1 da compra: mostra o resumo e espera confirmação explícita."""
        from baiaidle.twitch import (
            offer_purchase_state as twitch_offer_purchase_state,
            parse_shop_balance,
        )

        try:
            index = int(str(token).strip())
        except (TypeError, ValueError):
            index = -1

        offers = (self._last_twitch_shop or {}).get("offers") or []
        if not (0 <= index < len(offers)) or not isinstance(offers[index], dict):
            await self.show_twitch_shop(update, context)
            return

        offer = offers[index]
        name = (offer.get("name") or "Oferta").strip()
        meta = (offer.get("meta") or "").strip()
        price = (offer.get("price") or "").strip()
        limit = (offer.get("limit") or "").strip()
        balance = ((self._last_twitch_shop or {}).get("balance") or "").strip()

        lines = [
            "🧾 *CONFIRMAR COMPRA*",
            "━━━━━━━━━━━━━━━━━━━━━━━━━━",
            f"📦 *Item:* {self._md(name)}",
        ]
        if meta:
            lines.append(f"⏱️ *Duração:* {self._md(meta)}")
        if price:
            lines.append(f"💰 *Preço:* `{self._md(price)}` Streaming Coin")
        if balance:
            lines.append(f"🏦 *Saldo atual:* `{self._md(balance)}` Streaming Coin")
        if limit:
            lines.append(f"📊 *Limite:* {self._md(limit)}")
        lines += [
            "━━━━━━━━━━━━━━━━━━━━━━━━━━",
            "_Nada foi comprado ainda. Só clique em *Confirmar compra* se quiser gastar as moedas de verdade._",
        ]

        state = twitch_offer_purchase_state(offer, parse_shop_balance(balance))

        keyboard = []
        if not state["available"]:
            reason_text = {
                "limit": "limite do dia/total atingido para esta oferta.",
                "insufficient": "saldo menor que o preço da oferta.",
                "loading": "a loja ainda estava carregando quando você tocou aqui.",
                "unavailable": "o botão Comprar está bloqueado no jogo.",
            }.get(state["reason"], "oferta indisponível.")
            lines.insert(1, f"⛔ *Não dá para comprar agora:* {reason_text}")
            keyboard.append([
                InlineKeyboardButton("⛔ Indisponível", callback_data="btn_twitch_shop"),
            ])
        else:
            keyboard.append([
                InlineKeyboardButton(
                    "✅ Confirmar compra", callback_data=f"twshop_confirm_{index}"
                ),
            ])
        keyboard.append([
            InlineKeyboardButton("🔄 Atualizar Loja", callback_data="btn_twitch_shop"),
            InlineKeyboardButton("❌ Cancelar", callback_data="btn_twitch_shop"),
        ])
        await self.show_or_edit_menu(update, "\n".join(lines), InlineKeyboardMarkup(keyboard))

    async def confirm_twitch_purchase(self, update: Update, context: ContextTypes.DEFAULT_TYPE,
                                      token: str):
        """Etapa 2 da compra: executa de fato, após o OK do usuário."""
        from baiaidle.twitch import buy_twitch_offer, format_twitch_purchase_result

        query = update.callback_query
        if self._tw_purchase_running:
            if query:
                try:
                    await query.answer("Já existe uma compra em andamento.", show_alert=True)
                except Exception:
                    pass
            return

        try:
            index = int(str(token).strip())
        except (TypeError, ValueError):
            index = -1

        offers = (self._last_twitch_shop or {}).get("offers") or []
        if not (0 <= index < len(offers)) or not isinstance(offers[index], dict):
            await self.show_twitch_shop(update, context)
            return

        offer = offers[index]
        name = (offer.get("name") or "").strip()
        price = (offer.get("price") or "").strip()

        from baiaidle.twitch import offer_purchase_state

        state = offer_purchase_state(
            offer, (self._last_twitch_shop or {}).get("balance")
        )
        if not name or not state["available"]:
            await self.show_twitch_shop(update, context)
            return

        # Consome o token: um novo toque em "Confirmar" exige recarregar a loja.
        self._last_twitch_shop = {}
        self._tw_purchase_running = True
        left_open = False
        try:
            if not self.bot.tab:
                msg = "⚠️ Compra NÃO realizada: o bot não está com o jogo aberto."
            else:
                if query and query.message:
                    await query.message.reply_text(
                        f"🛒 Comprando *{self._md(name)}* por {self._md(price)} SC...",
                        parse_mode="Markdown",
                    )
                shot = Path("twitch_purchase_error.png")
                try:
                    async with self.action_lock:
                        self.bot.pause_hunt()
                        try:
                            result = await buy_twitch_offer(
                                self.bot.tab, name, price, screenshot_path=str(shot)
                            )
                        finally:
                            self.bot.resume_hunt()
                except Exception as e:
                    result = {"ok": False, "reason": "error", "detail": str(e)}

                msg = format_twitch_purchase_result(result)
                left_open = bool(result.get("shop_open"))

                if not result.get("ok") and result.get("screenshot"):
                    try:
                        with open(result["screenshot"], "rb") as photo:
                            await query.message.reply_photo(
                                photo=photo,
                                caption="🖥️ Tela do jogo no momento da tentativa de compra",
                            )
                    except Exception:
                        pass
                    Path(result["screenshot"]).unlink(missing_ok=True)
        finally:
            self._tw_purchase_running = False

        if query and query.message:
            await query.message.reply_text(msg)

        if left_open:
            # A janela da Twitch foi deixada aberta no jogo de propósito:
            # recarregar a loja aqui fecharia o aviso antes de você ver.
            return

        await self.show_twitch_shop(update, context)

    async def show_expedicao_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE = None):
        """Submenu: Painel e Controle da Expedição."""
        st = {}
        if self.bot.tab:
            async with self.action_lock:
                self.bot.pause_hunt()
                try:
                    st = await get_expedition_status(self.bot.tab)
                except Exception as e:
                    st = {"error": str(e)}
                finally:
                    self.bot.resume_hunt()

        if st.get("in_lobby"):
            members_str = ", ".join(st.get("members", [])) or "Aguardando..."
            text = (
                "🗺️ *SISTEMA • SALA DE EXPEDIÇÃO*\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🏷️ *Sala:* `{st.get('room_name')}`\n"
                f"👥 *Jogadores:* `{st.get('members_count')}`\n"
                f"📋 *Membros:* {members_str}\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                "_Você está aguardando no lobby da sala._"
            )
            keyboard = [
                [
                    InlineKeyboardButton("🚪 Sair do Grupo / Desfazer", callback_data="btn_expedicao_leave"),
                    InlineKeyboardButton("🔄 Atualizar", callback_data="sub_expedicao"),
                ],
                [
                    InlineKeyboardButton("🔙 Menu Principal", callback_data="btn_menu"),
                ],
            ]
        else:
            daily_map = st.get("daily_map") or "Não identificado"
            max_lvl = st.get("max_available_level", "N/A")
            ladder = st.get("ladder_label") or "N/A"
            can_create = "🟢 Disponível" if st.get("can_create") else "🔴 Em Cooldown"
            cd_note = f"\n🕒 *Aviso:* `{st.get('cooldown_note')}`" if st.get("cooldown_note") else ""
            def_char = get_setting("expedition_default_character", "")
            def_char_str = f"*{def_char}*" if def_char else "_Ativo no jogo_"

            text = (
                "🗺️ *SISTEMA • EXPEDIÇÃO DO DIA*\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"📅 *{daily_map}*\n"
                f"👤 *Personagem no Salão:* {st.get('current_character', 'N/A')}\n"
                f"📌 *Personagem Padrão:* {def_char_str}\n"
                f"🏆 *Maior Nível da Run:* `{max_lvl}` (Dinâmico)\n"
                f"🪜 *Escada:* {ladder}\n"
                f"⚡ *Criação de Sala:* {can_create}{cd_note}\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                "_Crie uma sala 'Go 10' com o maior nível liberado ou configure o personagem:_"
            )
            keyboard = [
                [
                    InlineKeyboardButton("🚪 Ver Salas Abertas", callback_data="btn_expedicao_rooms"),
                    InlineKeyboardButton("🚀 Criar Sala (Go 10 / Max)", callback_data="btn_action_expedicao_create"),
                ],
                [
                    InlineKeyboardButton(f"👤 Personagem ({def_char or 'Ativo'})", callback_data="sub_expedicao_chars"),
                    InlineKeyboardButton("🔄 Atualizar", callback_data="sub_expedicao"),
                ],
                [
                    InlineKeyboardButton("🔙 Menu Principal", callback_data="btn_menu"),
                ],
            ]

        await self.show_or_edit_menu(update, text, InlineKeyboardMarkup(keyboard))

    async def _render_expedition_rooms_menu(self, update: Update, res: dict, only_fit: bool = True, edit: bool = True):
        """Exibe a lista de salas de expedição com botões para entrar nas salas disponíveis."""
        if not res.get("success"):
            msg = f"❌ {res.get('message', 'Erro ao buscar salas de expedição.')}"
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Voltar à Expedição", callback_data="sub_expedicao")]])
            if edit:
                await self.show_or_edit_menu(update, msg, kb)
            elif update.message:
                await update.message.reply_text(msg, reply_markup=kb)
            return

        rooms = res.get("rooms") or []
        self._last_expedition_rooms = rooms
        char_str = res.get("character") or "Ativo"
        voc_str = res.get("active_voc") or ""
        filtro_str = "Só onde eu caibo" if only_fit else "Todas as salas"

        lines = [
            f"🚪 *SALAS DE EXPEDIÇÃO* (`{filtro_str}`)",
            "━━━━━━━━━━━━━━━━━━━━━━━━━━",
            f"👤 *Personagem:* {self._md(char_str)}",
            "",
        ]

        joinable_rooms = [r for r in rooms if r.get("joinable")]
        blocked_rooms = [r for r in rooms if not r.get("joinable")]

        if not rooms:
            lines.append("_Nenhuma sala aberta encontrada com este filtro._")
        else:
            if joinable_rooms:
                lines.append(f"🟢 *Disponíveis para entrar ({len(joinable_rooms)}):*")
                for r in joinable_rooms[:12]:
                    lvl_t = f"lvl {r['level']}" if r.get("level") is not None else "lvl ?"
                    chips = " · ".join(c["text"] for c in r.get("voc_chips", []))
                    chips_t = f" [{chips}]" if chips else ""
                    lines.append(
                        f"• `{r['index']}` *{self._md(r['name'])}* (`{r['count']}`) — {self._md(r.get('leader') or '?')} · {lvl_t}{chips_t}"
                    )
            else:
                lines.append("_Nenhuma sala aberta disponível para sua classe/sem senha no momento._")

            if blocked_rooms:
                lines.append(f"\n⛔ *Indisponíveis ({len(blocked_rooms)}):*")
                for r in blocked_rooms[:8]:
                    icon = "🔒" if r.get("is_private") else ("🚫" if r.get("voc_full") else "🔴")
                    lines.append(
                        f"• {icon} {self._md(r['name'])} (`{r['count']}`) — _{self._md(r.get('block_reason') or 'Indisponível')}_"
                    )

        kb = []
        for r in joinable_rooms[:10]:
            lvl_b = f"lvl {r['level']}" if r.get("level") is not None else ""
            lbl = f"🚪 Entrar: {r['name']} ({r['count']}) {lvl_b}".strip()
            kb.append([InlineKeyboardButton(lbl[:60], callback_data=f"exp_join_{r['index']}")])

        toggle_btn = (
            InlineKeyboardButton("🌐 Mostrar Todas", callback_data="btn_expedicao_rooms_all")
            if only_fit
            else InlineKeyboardButton("🎯 Só Onde Caibo", callback_data="btn_expedicao_rooms")
        )
        refresh_cb = "btn_expedicao_rooms" if only_fit else "btn_expedicao_rooms_all"
        kb.append([
            toggle_btn,
            InlineKeyboardButton("🔄 Atualizar Salas", callback_data=refresh_cb),
        ])
        kb.append([
            InlineKeyboardButton("🚀 Criar Sala", callback_data="btn_action_expedicao_create"),
            InlineKeyboardButton("🔙 Voltar", callback_data="sub_expedicao"),
        ])

        text = "\n".join(lines)
        markup = InlineKeyboardMarkup(kb)
        if edit:
            await self.show_or_edit_menu(update, text, markup)
        elif update.callback_query and update.callback_query.message:
            await update.callback_query.message.reply_text(text, reply_markup=markup, parse_mode="Markdown")
        elif update.message:
            await update.message.reply_text(text, reply_markup=markup, parse_mode="Markdown")

    @authorized_only
    async def text_menu_router(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Roteador para a barra de botões persistente inferior (Dock)."""
        if not update.message or not update.message.text:
            return

        text = update.message.text.strip()
        if text in ["🎛️ Menu Principal", "Menu Principal", "menu", "Menu"]:
            await self.show_main_menu(update, context)
        elif text in ["📊 Status", "Status", "status"]:
            await self.status(update, context)
        elif text in ["🗺️ Hunts", "Hunts", "hunts"]:
            await self.show_hunts_menu(update, context)
        elif text in ["🎯 Missões", "Missões", "Missoes", "missoes"]:
            await self.show_missoes_menu(update, context)
        elif text in ["⚔️ Expedição", "🗺️ Expedição", "Expedição", "expedicao", "Expedicao"]:
            await self.show_expedicao_menu(update, context)
        elif text in ["🧘‍♂️ Treino / Casa", "Treino", "Casa"]:
            await self.show_treino_menu(update, context)
        elif text in ["⚙️ Configurações", "Configurações", "Configs", "config"]:
            await self.config(update, context)
        elif text in ["📖 Codex", "Codex", "codex"]:
            await self.show_codex_menu(update, context)
        elif text in ["🎉 Eventos", "Eventos", "Eventos & Overlays", "eventos", "overlays"]:
            await self.show_eventos_menu(update, context)
        elif text in ["🏛️ Ruínas", "Ruinas", "ruinas", "Masmorras", "masmorras"]:
            await self.ruinas(update, context)
        elif text in ["⚔️ Arena", "Arena", "arena", "PvP", "pvp"]:
            await self.arena(update, context)
        elif text in ["📺 Twitch", "Twitch", "twitch"]:
            await self.show_twitch_menu(update, context)
        elif text.lower() in ["reiniciar", "restart", "reiniciar jogo", "reiniciar sessão", "reiniciar pagina"]:
            await self.reiniciar(update, context)
        elif text in ["❓ Ajuda", "Ajuda", "ajuda", "help"]:
            await self.help(update, context)

    def format_config_message(self, settings: dict) -> str:
        """Formata o texto de apresentação do Painel de Configurações."""
        vendas_icon = "🟢 Ativado" if settings.get("notify_sales", True) else "🔴 Desativado"
        tasks_icon = "🟢 Ativado" if settings.get("notify_tasks", True) else "🔴 Desativado"
        auto_m_icon = "🟢 Ativado" if settings.get("auto_missions_after_boss", True) else "🔴 Desativado"
        arvore_icon = "🟢 Ativado" if settings.get("auto_tree_enabled", True) else "🔴 Desativado"
        codex_icon = "🟢 Ativado" if settings.get("codex_focus_enabled", False) else "🔴 Desativado"
        attrs = settings.get("stash_attributes", [])
        attrs_str = ", ".join(attrs) if attrs else "Nenhum"

        return (
            "⚙️ *PAINEL DE CONFIGURAÇÕES RÁPIDAS*\n\n"
            f"⚡ *Stamina para Treino:* `{settings.get('stamina_treino', 20)}%` (pausa hunt e vai treinar)\n"
            f"🔋 *Stamina de Retorno:* `{settings.get('stamina_retorno', 100)}%` (volta à hunt pós-treino)\n"
            f"📦 *Guardar no Baú:* `Tier {settings.get('min_tier_stash', 4)}+`\n"
            f"💎 *Atributos no Baú:* `{attrs_str}`\n"
            f"⏱️ *Watchdog Antitravamento:* `{settings.get('watchdog_minutes', 10)} min`\n"
            f"📖 *Auto Foco no Codex:* {codex_icon}\n"
            f"🌳 *Auto Árvore de Habilidades:* {arvore_icon}\n"
            f"🚀 *Auto Missões (Pós-Boss):* {auto_m_icon}\n"
            f"🔔 *Notificar Vendas:* {vendas_icon}\n"
            f"🎯 *Notificar Tasks (120s):* {tasks_icon}\n\n"
            "_Toque nos botões abaixo para alterar os parâmetros:_"
        )

    def get_config_keyboard(self, settings: dict) -> InlineKeyboardMarkup:
        """Retorna os botões inline para o Painel de Configurações."""
        vendas_label = "🔔 Vendas: ON" if settings.get("notify_sales", True) else "🔕 Vendas: OFF"
        tasks_label = "🎯 Tasks: ON" if settings.get("notify_tasks", True) else "🎯 Tasks: OFF"
        auto_m_label = "🚀 Auto Missões: ON" if settings.get("auto_missions_after_boss", True) else "🚀 Auto Missões: OFF"
        arvore_label = "🌳 Árvore: ON" if settings.get("auto_tree_enabled", True) else "🌳 Árvore: OFF"
        codex_label = "📖 Codex: ON" if settings.get("codex_focus_enabled", False) else "📖 Codex: OFF"
        attrs = settings.get("stash_attributes", [])

        keyboard = [
            [
                InlineKeyboardButton(f"⚡ Treino ({settings.get('stamina_treino', 20)}%)", callback_data="cfg_menu_treino"),
                InlineKeyboardButton(f"🔋 Retorno ({settings.get('stamina_retorno', 100)}%)", callback_data="cfg_menu_retorno"),
            ],
            [
                InlineKeyboardButton(f"📦 Baú (Tier {settings.get('min_tier_stash', 4)}+)", callback_data="cfg_menu_tier"),
                InlineKeyboardButton(f"💎 Atributos ({len(attrs)})", callback_data="cfg_menu_attrs"),
            ],
            [
                InlineKeyboardButton(f"⏱️ Watchdog ({settings.get('watchdog_minutes', 10)}m)", callback_data="cfg_menu_wd"),
                InlineKeyboardButton(codex_label, callback_data="cfg_toggle_codex"),
            ],
            [
                InlineKeyboardButton(arvore_label, callback_data="cfg_toggle_arvore"),
                InlineKeyboardButton(auto_m_label, callback_data="cfg_toggle_auto_missions"),
            ],
            [
                InlineKeyboardButton(vendas_label, callback_data="cfg_toggle_sales"),
                InlineKeyboardButton(tasks_label, callback_data="cfg_toggle_tasks"),
            ],
            [
                InlineKeyboardButton("🔄 Atualizar", callback_data="cfg_refresh"),
                InlineKeyboardButton("🔙 Menu Principal", callback_data="btn_menu"),
            ],
        ]
        return InlineKeyboardMarkup(keyboard)

    @authorized_only
    async def menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Exibe o Painel Principal do Sistema."""
        await self.show_main_menu(update, context)

    @authorized_only
    async def config(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Exibe o painel de configurações rápidas."""
        settings = load_settings()
        text = self.format_config_message(settings)
        await self.show_or_edit_menu(update, text, self.get_config_keyboard(settings))

    def get_help_text(self) -> str:
        """Texto do guia de comandos (/help e botão Ajuda)."""
        return """
🤖 BAIAK IDLE BOT • GUIA DE COMANDOS

🎛️ Painel e Controle:
• /menu (ou /atalhos) - Painel interativo com botões de atalho rápido
• /start - Inicia a automação e abre o painel
• /stop - Para o bot
• /status - Exibe estado atual, hunt, stamina e ganhos
• /party - Status detalhado dos personagens (HP, Mana, XP)
• /print - Tira print da tela do jogo e envia aqui
• /ajuda (ou /help) - Mostra este guia de comandos

🗺️ Hunts & Combate:
• /hunts - Lista todos os mapas de caça disponíveis com níveis
• /hunt <id/nome> (ou /ir) - Muda a party para a hunt desejada
• /bosses - Lista bosses disponíveis e cargas restantes
• /autoboss [ids] - Inicia sequência de AutoBoss
• /stopautoboss - Interrompe o AutoBoss e retorna à Hunt
• /setautoboss <ids> (ou /autoboss_preset) - Salva lista padrão permanente
• /setbossdiff <facil|media|dificil> (ou /bossdiff) - Define a dificuldade dos bosses
• /bosslevels - Histórico de níveis máximos e bloqueios por boss (use /bosslevels reset)
• /autoboss_on - Ativa agendamento diário automático às 00h
• /autoboss_off - Desativa agendamento diário às 00h
• /autoboss_status - Exibe painel e status do agendador

🎯 Missões, Eventos & Tasks:
• /guildtask (ou /task) - Gerencia tasks da Guilda (entregar/pegar)
• /task [diaria|semanal] <facil|media|dificil> - Aceita task específica
• /passe (ou /passetask) - Gerencia missões do Passe de Batalha
• /passetask <facil|media|dificil> - Aceita missão específica do Passe
• /automissoes [on|off] - Liga/desliga missões automáticas pós-boss
• /halloween [on|off|entrar] (ou /invasao) - Gerencia Invasão de Halloween
• /daily - Coleta a recompensa diária
• /expedicao - Status do salão de expedição do dia e cooldown
• /expedicao salas - Lista salas abertas para entrar direto pelo bot
• /expedicao entrar <nome> - Entra em uma sala aberta pelo nome
• /criarsala - Cria sala de expedição ('Go 10' com maior nível dinâmico)
• /setexpchar <nome/voc> - Define o personagem padrão para expedições
• /expedicao criar [nome] [auto_start] [nivel] - Cria sala personalizada
• /expedicao sair - Sai ou desfaz o grupo da expedição
• /ruinas - Masmorras das Ruínas (garantia/pity e multiplicador 1x-2x)
• /arena - Arena PvP (elo, cargas, lutas e histórico)

🎉 Eventos & Overlays do Jogo:
• /eventos - Mostra eventos ativos no jogo (banner, modal, avisos)
• /overlays - Lista os overlays visíveis (conexão, fila, manutenção, treino, etc.)
• /recuperar (ou /fechar) - Fecha modais/avisos e recupera a sessão
• /reiniciar (ou /restart) - Recarrega a página (/jogar) e reinicia a sessão

📺 Twitch (Streaming Coin):
• /twitch - Mostra status do chat e a última contagem lida
• /twitch start - Inicia o chat da Twitch (conta vinculada)
• /twitch stop - Para o chat da Twitch
• /twitch check - Lê agora "Sua contagem agora" no jogo
• /twitch loja - Abre a Loja da Twitch (saldo e ofertas; compra só com confirmação)
• O verificador confere a contagem a cada 5 min e avisa quando o estado muda

🌳 Progressão & Treino:
• /arvore [on|off|run] - Gerencia e aloca pontos da Árvore de Habilidades
• /codex [on|off|foco|fila|entregar] - Foco automático em atributos do Codex
• /treino - Força ida imediata para o Treino Online
• /casa - Força ida imediata para os Dummies da Casa

⚙️ Configurações & Proteção de Loot:
• /config (ou /painel) - Painel interativo de configurações rápidas
• /defaulthunt [nome] - Define hunt padrão de segurança e retorno pós-treino
• /settier <numero> - Define tier mínimo para salvar item no baú (ex: /settier 4)
• /setattrs <atributos> - Salva itens com atributos específicos (ex: /setattrs exp, onslaught)

🛠️ Manutenção & Diagnóstico:
• /reset - Zera o Hunt Analyzer no jogo e estatísticas do bot
• /debughunt - Salva o HTML das hunts para depuração
"""

    @authorized_only
    async def help(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self.reply_safe(update, self.get_help_text().strip())


# ================================================================
# FUNÇÃO PRINCIPAL (MAIN)
# ================================================================

async def main():
    if not TELEGRAM_BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN não configurado no .env.")

    if TELEGRAM_ALLOWED_USER_ID is None:
        print("=" * 60)
        print("⚠️  TELEGRAM_ALLOWED_USER_ID NÃO CONFIGURADO NO .env")
        print("⚠️  O bot está BLOQUEADO: nenhum comando será aceito.")
        print("⚠️  Envie qualquer mensagem ao bot para receber seu ID,")
        print("⚠️  defina TELEGRAM_ALLOWED_USER_ID=<seu id> e reinicie.")
        print("=" * 60)

    controller = TelegramController()

    request = HTTPXRequest(
        connection_pool_size=8,
        connect_timeout=30.0,
        read_timeout=30.0,
        write_timeout=30.0,
        pool_timeout=30.0,
    )

    application = (
        Application.builder()
        .token(TELEGRAM_BOT_TOKEN)
        .request(request)
        .build()
    )

    controller.application = application

    # Registro de Handlers de Comandos
    application.add_handler(CommandHandler("start", controller.start))
    application.add_handler(CommandHandler("stop", controller.stop))
    application.add_handler(CommandHandler("status", controller.status))
    application.add_handler(CommandHandler("party", controller.party))
    application.add_handler(CommandHandler("hunts", controller.hunts))
    application.add_handler(CommandHandler("hunt", controller.hunt))
    application.add_handler(CommandHandler("ir", controller.hunt))
    application.add_handler(CommandHandler("debughunt", controller.debughunt))
    application.add_handler(CommandHandler("bosses", controller.bosses))
    application.add_handler(CommandHandler("autoboss", controller.autoboss))
    application.add_handler(CommandHandler("stopautoboss", controller.stopautoboss))
    application.add_handler(CommandHandler("setautoboss", controller.setautoboss))
    application.add_handler(CommandHandler("autoboss_preset", controller.setautoboss))
    application.add_handler(CommandHandler("setbossdiff", controller.setbossdiff))
    application.add_handler(CommandHandler("bossdiff", controller.setbossdiff))
    application.add_handler(CommandHandler("autoboss_on", controller.autoboss_on))
    application.add_handler(CommandHandler("autoboss_off", controller.autoboss_off))
    application.add_handler(CommandHandler("autoboss_status", controller.autoboss_status))
    application.add_handler(CommandHandler("bosslevels", controller.bosslevels))
    application.add_handler(CommandHandler("treino", controller.treino))
    application.add_handler(CommandHandler("casa", controller.casa))
    application.add_handler(CommandHandler("guildtask", controller.guildtask))
    application.add_handler(CommandHandler("task", controller.task))
    application.add_handler(CommandHandler("passe", controller.passe))
    application.add_handler(CommandHandler("passetask", controller.passetask))
    application.add_handler(CommandHandler("automissoes", controller.automissoes))
    application.add_handler(CommandHandler("halloween", controller.halloween))
    application.add_handler(CommandHandler("invasao", controller.halloween))
    application.add_handler(CommandHandler("arvore", controller.arvore))
    application.add_handler(CommandHandler("codex", controller.codex))
    application.add_handler(CommandHandler("reset", controller.reset))
    application.add_handler(CommandHandler("daily", controller.daily))
    application.add_handler(CommandHandler("expedicao", controller.expedicao))
    application.add_handler(CommandHandler("ruinas", controller.ruinas))
    application.add_handler(CommandHandler("arena", controller.arena))
    application.add_handler(CommandHandler("criarsala", controller.criarsala))
    application.add_handler(CommandHandler("setexpchar", controller.setexpchar))
    application.add_handler(CommandHandler("menu", controller.menu))
    application.add_handler(CommandHandler("atalhos", controller.menu))
    application.add_handler(CommandHandler("config", controller.config))
    application.add_handler(CommandHandler("painel", controller.config))
    application.add_handler(CommandHandler("defaulthunt", controller.defaulthunt))
    application.add_handler(CommandHandler("settier", controller.settier))
    application.add_handler(CommandHandler("setattrs", controller.setattrs))
    application.add_handler(CommandHandler("recuperar", controller.recover))
    application.add_handler(CommandHandler("fechar", controller.recover))
    application.add_handler(CommandHandler("reiniciar", controller.reiniciar))
    application.add_handler(CommandHandler("restart", controller.reiniciar))
    application.add_handler(CommandHandler("eventos", controller.eventos))
    application.add_handler(CommandHandler("overlays", controller.overlays))
    application.add_handler(CommandHandler("twitch", controller.twitch))
    application.add_handler(CommandHandler("print", controller.print_screen))
    application.add_handler(CommandHandler("help", controller.help))
    application.add_handler(CommandHandler("ajuda", controller.help))

    # Registro do Ouvinte de Botões Inline
    application.add_handler(CallbackQueryHandler(controller.inline_button_handler))

    # Registro de Cliques nos Botões do Teclado Persistente (Dock Inferior)
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, controller.text_menu_router))

    print("Conectando ao Telegram...")

    # Inicialização resiliente com retries para lidar com flutuações de rede e rate limits
    max_init_retries = 5
    for attempt in range(1, max_init_retries + 1):
        try:
            await application.initialize()
            break
        except RetryAfter as e:
            wait_time = int(e.retry_after) + 1
            print(f"⚠️ Telegram Flood Control: aguardando {wait_time}s antes de tentar novamente (tentativa {attempt}/{max_init_retries})...")
            await asyncio.sleep(wait_time)
        except (TimedOut, NetworkError) as e:
            print(f"⚠️ Falha de rede ao conectar no Telegram ({e}). Tentando novamente em 3s (tentativa {attempt}/{max_init_retries})...")
            await asyncio.sleep(3)
        except Exception as e:
            if attempt == max_init_retries:
                raise
            print(f"⚠️ Erro ao inicializar Telegram ({e}). Tentando novamente em 3s...")
            await asyncio.sleep(3)

    await controller.setup_commands()
    await application.start()
    await application.updater.start_polling(drop_pending_updates=True)

    print("\n" + "=" * 40)
    print("TELEGRAM CONTROLLER")
    print("=" * 40)
    print("Telegram online.")
    print("Use /start para iniciar o bot.")
    print("=" * 40 + "\n")

    try:
        await asyncio.Event().wait()
    finally:
        print("\nEncerrando bot do Telegram...")
        cancel_daily_schedule()
        stop_autoboss_scheduler()
        # Garante o fechamento limpo do navegador evitando processos órfãos
        if controller.bot.is_running():
            print("Parando GameBot e liberando navegador Chromium...")
            try:
                await controller.bot.stop()
            except Exception as e:
                print(f"Erro ao parar GameBot durante shutdown: {e}")

        await application.updater.stop()
        await application.stop()
        await application.shutdown()
        print("Telegram encerrado com sucesso.")


# ================================================================
# ENTRADA
# ================================================================

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nPrograma interrompido pelo usuário.")