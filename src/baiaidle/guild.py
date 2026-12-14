import asyncio
import json

from baiaidle.hunts import get_hunt_level, get_hunt_info
from baiaidle.missions import set_active_guild_task, clear_active_guild_task


def extract_execute_result(result):
    try:
        return result["result"]["result"].get("value")
    except (TypeError, KeyError, AttributeError):
        return result


def parse_json_result(result):
    value = extract_execute_result(result)
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return None
    return value


async def ensure_hunt_menus_closed(tab):
    """Garante que nenhum menu de teleporte ou picker modal de hunt esteja aberto na tela."""
    js = """
    (() => {
        const pickerClose = document.getElementById('picker-modal-close') 
            || document.querySelector('#picker-modal .close, .picker-close');
        if (pickerClose && pickerClose.offsetParent !== null) {
            pickerClose.click();
        }

        const tpMenu = document.getElementById('teleport-menu');
        if (tpMenu && tpMenu.offsetParent !== null && !tpMenu.classList.contains('hidden') && tpMenu.style.display !== 'none') {
            window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', code: 'Escape', keyCode: 27 }));
        }
        return true;
    })()
    """
    await tab.execute_script(js)
    await asyncio.sleep(0.2)


async def open_guild_activities(tab, pill: str = "daily", timeout: float = 8.0) -> bool:
    """
    Abre o menu da Guild, navega para a aba "Atividades" e seleciona a pílula desejada
    (daily/semanal/boss). Aguarda o carregamento dos cards/seções.
    """
    print(f"Abrindo Guild > Atividades > {pill.capitalize()}...")
    await ensure_hunt_menus_closed(tab)

    # 1. Abre o menu da Guild (via botão direto ou menu Social)
    js_open = """
    (() => {
        const modal = document.querySelector('.gw-modal');
        if (modal && modal.offsetParent !== null) return JSON.stringify({ modal_open: true });
        const btnGuild = document.getElementById('tab-guild') || document.querySelector('[data-tab="guild"]');
        if (btnGuild && btnGuild.offsetParent !== null) { btnGuild.click(); return JSON.stringify({ modal_open: false, clicked: "guild" }); }
        const btnSocial = document.getElementById('tab-social');
        if (btnSocial) btnSocial.click();
        return JSON.stringify({ modal_open: false, clicked: "social" });
    })()
    """
    res = await tab.execute_script(js_open)
    info = parse_json_result(res)
    if not isinstance(info, dict):
        info = {}

    if not info.get("modal_open"):
        await asyncio.sleep(0.3)
        await tab.execute_script("""
        (() => { const b = document.getElementById('tab-guild') || document.querySelector('[data-tab="guild"]'); if (b) b.click(); return true; })()
        """)

    # 2. Aguarda modal abrir
    start = asyncio.get_running_loop().time()
    modal_opened = False
    while (asyncio.get_running_loop().time() - start) < (timeout / 2):
        st = parse_json_result(await tab.execute_script("""
        (() => { const m = document.querySelector('.gw-modal'); return JSON.stringify({ w: m ? m.getBoundingClientRect().width : 0 }); })()
        """))
        if isinstance(st, dict) and st.get("w", 0) > 0:
            modal_opened = True
            break
        await asyncio.sleep(0.25)

    if not modal_opened:
        print("[Guild] Aviso: Modal da Guild não abriu a tempo.")
        return False

    # 3. Clica na aba "Atividades" (data-group="act")
    await tab.execute_script("""
    (() => { const t = Array.from(document.querySelectorAll('.gw-tab')).find(x => x.getAttribute('data-group') === 'act'); if (t) t.click(); return !!t; })()
    """)

    # Aguarda a aba "Atividades" ficar ativa (classe 'active') e as pills aparecerem
    start = asyncio.get_running_loop().time()
    while (asyncio.get_running_loop().time() - start) < (timeout / 2):
        st = parse_json_result(await tab.execute_script("""
        (() => {
            const actTab = Array.from(document.querySelectorAll('.gw-tab')).find(x => x.getAttribute('data-group') === 'act');
            const pills = document.querySelector('#gw-pills');
            return JSON.stringify({
                act_active: actTab ? actTab.classList.contains('active') : false,
                pills_visible: pills ? pills.offsetParent !== null : false,
            });
        })()
        """))
        if isinstance(st, dict) and st.get("act_active") and st.get("pills_visible"):
            break
        await asyncio.sleep(0.2)

    # 4. Clica na pílula desejada (daily/weekly/boss)
    pill_selector = f'#gw-pills .gw-pill[data-pill="{pill}"]'
    await tab.execute_script(f"""
    (() => {{ const p = document.querySelector('{pill_selector}'); if (p) p.click(); return !!p; }})()
    """)

    # Aguarda a pílula ficar ativa e os cards carregarem
    start = asyncio.get_running_loop().time()
    while (asyncio.get_running_loop().time() - start) < (timeout / 2):
        st = parse_json_result(await tab.execute_script("""
        (() => {
            const pill = document.querySelector('#gw-pills .gw-pill.on');
            const secs = document.querySelectorAll('.gwt-sec');
            const cards = document.querySelectorAll('.gwt-card');
            return JSON.stringify({
                pill_active: pill ? pill.getAttribute('data-pill') : '',
                secs: secs.length,
                cards: cards.length,
                ready: secs.length > 0 || cards.length > 0,
            });
        })()
        """))
        if isinstance(st, dict) and st.get("ready"):
            break
        await asyncio.sleep(0.2)

    # 5. Aguarda carregar cards/seções
    start = asyncio.get_running_loop().time()
    while (asyncio.get_running_loop().time() - start) < timeout:
        loaded = parse_json_result(await tab.execute_script("""
        (() => {
            const modal = document.querySelector('.gw-modal');
            if (!modal || modal.offsetParent === null) return JSON.stringify({ ready: false, reason: "no_modal" });
            const secs = document.querySelectorAll('.gwt-sec');
            const cards = document.querySelectorAll('.gwt-card');
            return JSON.stringify({ ready: secs.length > 0 || cards.length > 0, secs: secs.length, cards: cards.length });
        })()
        """))
        if isinstance(loaded, dict) and loaded.get("ready"):
            await asyncio.sleep(0.3)
            return True
        await asyncio.sleep(0.3)

    # fallback
    final = parse_json_result(await tab.execute_script("""
    (() => { const c = document.querySelectorAll('.gwt-card'); const s = document.querySelectorAll('.gwt-sec'); return c.length > 0 || s.length > 0; })()
    """))
    return bool(final)


# Alias retrocompatível
async def open_guild_tasks(tab, timeout: float = 8.0) -> bool:
    """Alias: abre na aba Diárias por padrão (comportamento legado)."""
    return await open_guild_activities(tab, "daily", timeout)


async def close_guild_modal(tab):
    """Fecha a janela da Guilda se estiver aberta e garante que modais estejam limpos."""
    js = """
    (() => {
        const btn = document.querySelector('.gw-modal .gw-x, .gw-x');
        if (btn && btn.offsetParent !== null) { btn.click(); return true; }
        return false;
    })()
    """
    await tab.execute_script(js)
    await asyncio.sleep(0.3)
    await ensure_hunt_menus_closed(tab)


async def _switch_guild_pill(tab, pill: str):
    """Alterna para a pílula diaria/semanal/boss dentro da aba Atividades."""
    await tab.execute_script(f"""
    (() => {{ const p = document.querySelector('#gw-pills .gw-pill[data-pill="{pill}"]'); if (p) p.click(); return !!p; }})()
    """)

    # Aguarda a pílula ficar ativa e os cards carregarem
    start = asyncio.get_running_loop().time()
    while (asyncio.get_running_loop().time() - start) < 8.0:
        st = parse_json_result(await tab.execute_script("""
        (() => {
            const pill = document.querySelector('#gw-pills .gw-pill.on');
            const secs = document.querySelectorAll('.gwt-sec');
            const cards = document.querySelectorAll('.gwt-card');
            return JSON.stringify({
                pill_active: pill ? pill.getAttribute('data-pill') : '',
                secs: secs.length,
                cards: cards.length,
                ready: secs.length > 0 || cards.length > 0,
            });
        })()
        """))
        if isinstance(st, dict) and st.get("ready") and st.get("pill_active") == pill:
            break
        await asyncio.sleep(0.2)


async def _ensure_guild_pill(tab, category: str | None):
    """
    Garante que a pílula correta (daily/weekly) esteja ativa para a categoria dada.
    category: 'diaria' | 'semanal' | None (não troca se None).
    """
    if not category:
        return
    pill = "weekly" if category == "semanal" else "daily"
    current = parse_json_result(await tab.execute_script("""
    (() => { const p = document.querySelector('#gw-pills .gw-pill.on'); return p ? p.getAttribute('data-pill') : ''; })()
    """))
    if current != pill:
        await _switch_guild_pill(tab, pill)


async def interact_with_guild_tasks(tab, action="read", target_task_name=None, target_category=None):
    """
    Lê, aceita ou entrega tasks extraindo recompensas, seções (diárias/semanais)
    e metadados da Guilda. Assume que a aba Atividades já está aberta na pílula correta.
    """
    safe_action = json.dumps(action)
    safe_target = json.dumps(target_task_name) if target_task_name else "null"
    safe_category = json.dumps(target_category) if target_category else "null"

    js = f"""
    (() => {{
        const repEl = document.querySelector('.gwt-rep .amt');
        const hints = Array.from(document.querySelectorAll('.gwt-rep .hint')).map(h => h.innerText.trim());
        let decayHint = '', buffHint = '';
        hints.forEach(h => {{
            const l = h.toLowerCase();
            if (l.includes('cair em') || l.includes('reputação')) decayHint = h;
            if (l.includes('buff') || l.includes('base')) buffHint = h;
        }});

        const mutedEl = document.querySelector('.gw-body .gw-muted');
        const mutedText = mutedEl ? mutedEl.innerText.trim() : '';
        let guildLevel = '';
        const m = mutedText.match(/N[ií]vel de refer[êe]ncia da guild:\\s*(\\d+)/i);
        if (m) guildLevel = m[1];

        let dailyReset = '', weeklyReset = '';

        function parseCard(card, category, categoryLabel, resetTime) {{
            const nameEl = card.querySelector('.gwt-name');
            if (!nameEl) return null;
            const name = nameEl.innerText.trim();
            const btnEl = card.querySelector('.gw-btn');
            const trackBtn = card.querySelector('.gwt-track');
            const goHuntBtn = card.querySelector('.gwt-gohunt');
            const barEl = card.querySelector('.gwt-bar i');
            const diffEl = card.querySelector('.gwt-diff');
            const starsEl = card.querySelector('.gwt-stars');
            const whereEl = card.querySelector('.gwt-where');
            const countEl = card.querySelector('.gwt-count');
            const stateEl = card.querySelector('.gwt-state');

            const paySpans = card.querySelectorAll('.gwt-pay span b');
            const points = paySpans.length > 0 ? paySpans[0].innerText.trim() : '0';
            const exp = paySpans.length > 1 ? paySpans[1].innerText.trim() : '0';
            const rep = paySpans.length > 2 ? paySpans[2].innerText.trim() : '0';

            const countText = countEl ? countEl.innerText.trim() : '0';
            const stateText = stateEl ? stateEl.innerText.trim() : '';
            const stars = starsEl ? starsEl.innerText.trim() : '';
            const monsters = whereEl ? whereEl.innerText.trim() : '';

            let btnText = "", isDisabled = true;
            if (btnEl) {{ btnText = btnEl.innerText.trim(); isDisabled = btnEl.disabled; }}

            const progress = barEl ? parseFloat(barEl.style.width || '0') : 0;
            const isTracking = trackBtn ? trackBtn.classList.contains('on') : false;
            const hasGoHunt = !!goHuntBtn;
            const isInProgress = hasGoHunt || stateText.toLowerCase().includes('andamento') || (progress > 0 && progress < 100);
            const isCompleted = progress >= 100 || stateText.toLowerCase().includes('concluid') || btnText.toLowerCase().includes('entregar') || btnText.toLowerCase().includes('completar');

            let difficulty = diffEl ? diffEl.innerText.trim().toLowerCase() : '';
            if (!difficulty) {{
                if (card.classList.contains('gwt-easy')) difficulty = 'facil';
                else if (card.classList.contains('gwt-medium')) difficulty = 'media';
                else if (card.classList.contains('gwt-hard')) difficulty = 'dificil';
                else difficulty = 'desconhecida';
            }}
            difficulty = difficulty.replace('á','a').replace('é','e').replace('í','i');

            if ({safe_action} !== "read" && name.toLowerCase() === ({safe_target} || '').toLowerCase()) {{
                let catMatch = true;
                if ({safe_category} && category !== {safe_category}) catMatch = false;
                if (catMatch) {{
                    if ({safe_action} === "accept" && btnEl && !isDisabled && btnText.toLowerCase().includes('aceitar')) btnEl.click();
                    else if ({safe_action} === "deliver" && (btnEl || isCompleted)) {{ if (btnEl && !isDisabled) btnEl.click(); }}
                }}
            }}

            return {{
                name, category, category_label: categoryLabel, reset_time: resetTime,
                difficulty, stars, monsters, count_text: countText, state: stateText,
                button: btnText, disabled: isDisabled, progress_pct: progress,
                has_track: !!trackBtn, is_tracking: isTracking, has_gohunt: hasGoHunt,
                is_in_progress: isInProgress, is_completed: isCompleted,
                pay_points: points, pay_exp: exp, pay_rep: rep
            }};
        }}

        const sections = Array.from(document.querySelectorAll('.gwt-sec'));
        const tasks = [];

        if (sections.length > 0) {{
            sections.forEach(sec => {{
                const titleEl = sec.querySelector('.gwt-sec-t');
                const resetEl = sec.querySelector('.gwt-sec-r');
                const secTitle = titleEl ? titleEl.innerText.trim() : '';
                const resetTime = resetEl ? resetEl.innerText.trim() : '';

                const isWeekly = secTitle.toLowerCase().includes('seman');
                const category = isWeekly ? 'semanal' : 'diaria';
                const categoryLabel = isWeekly ? 'Semanal' : 'Diária';
                if (isWeekly) weeklyReset = resetTime; else dailyReset = resetTime;

                let grid = sec.nextElementSibling;
                while (grid && !grid.classList.contains('gwb-grid')) grid = grid.nextElementSibling;
                if (!grid) return;

                Array.from(grid.querySelectorAll('.gwt-card')).forEach(card => {{
                    const parsed = parseCard(card, category, categoryLabel, resetTime);
                    if (parsed) tasks.push(parsed);
                }});
            }});
        }}

        // Boss view detection: tem elementos .gwbs-* mas NÃO tem .gwt-sec
        const isBossView = !sections.length && document.querySelector('.gwbs-next, .gwbs-when, .gwbs-hs');

        if (tasks.length === 0 && !isBossView) {{
            Array.from(document.querySelectorAll('.gwt-card')).forEach(card => {{
                const parsed = parseCard(card, 'diaria', 'Diária', '');
                if (parsed) tasks.push(parsed);
            }});
        }}

        return JSON.stringify({{
            overview: {{ reputation: repEl ? repEl.innerText.trim() : '', decay_hint: decayHint, buff_hint: buffHint,
                       guild_level: guildLevel, daily_reset: dailyReset, weekly_reset: weeklyReset }},
            tasks: tasks
        }});
    }})()
    """
    result = await tab.execute_script(js)
    data = parse_json_result(result)
    if isinstance(data, dict) and "tasks" in data:
        for t in data["tasks"]:
            t["level"] = get_hunt_level(t.get("name", "")) or get_hunt_level(t.get("monsters", ""))
    elif isinstance(data, list):
        for t in data:
            t["level"] = get_hunt_level(t.get("name", "")) or get_hunt_level(t.get("monsters", ""))
    return data


async def read_guild_tasks_all(tab):
    """
    Lê tasks de TODAS as pílulas (diária, semanal, boss) e retorna consolidado.
    Usado pelo auto_select_best_guild_task para avaliar semanais + diárias.
    """
    all_tasks = []
    overview = {}
    for pill in ("daily", "weekly"):
        await _switch_guild_pill(tab, pill)
        data = await interact_with_guild_tasks(tab, action="read")
        if isinstance(data, dict):
            if not overview:
                overview = data.get("overview", {})
            all_tasks.extend(data.get("tasks", []))
        elif isinstance(data, list):
            all_tasks.extend(data)
    return {"overview": overview, "tasks": all_tasks}


async def go_to_guild_task_hunt(tab, task_name=None, category=None):
    """Clica no botão nativo 'Ir para a hunt' (.gwt-gohunt) do card da task."""
    safe_target = json.dumps(task_name) if task_name else "null"
    safe_category = json.dumps(category) if category else "null"

    js = f"""
    (() => {{
        const cards = Array.from(document.querySelectorAll('.gwt-card'));
        let targetCard = null;
        if ({safe_target}) {{
            for (const card of cards) {{
                const nameEl = card.querySelector('.gwt-name');
                const name = nameEl ? nameEl.innerText.trim() : '';
                if (name.toLowerCase() === ({safe_target} || '').toLowerCase()) {{
                    if ({safe_category}) {{
                        const sec = card.closest('.gwb-grid')?.previousElementSibling;
                        const secTitle = sec ? (sec.querySelector('.gwt-sec-t')?.innerText || '') : '';
                        if ({safe_category} === 'semanal' && !secTitle.toLowerCase().includes('seman')) continue;
                        if ({safe_category} === 'diaria' && !secTitle.toLowerCase().includes('di')) continue;
                    }}
                    targetCard = card; break;
                }}
            }}
        }}
        if (!targetCard && {safe_target}) {{
            for (const card of cards) {{
                const nameEl = card.querySelector('.gwt-name');
                const name = nameEl ? nameEl.innerText.trim() : '';
                if (name.toLowerCase() === ({safe_target} || '').toLowerCase()) {{ targetCard = card; break; }}
            }}
        }}
        if (!targetCard) targetCard = cards.find(c => c.querySelector('.gwt-gohunt'));

        if (targetCard) {{
            const trackBtn = targetCard.querySelector('.gwt-track');
            if (trackBtn && !trackBtn.classList.contains('on')) trackBtn.click();
            const btn = targetCard.querySelector('.gwt-gohunt');
            if (btn) {{ btn.click(); return true; }}
        }}
        return false;
    }})()
    """
    res = await tab.execute_script(js)
    return bool(extract_execute_result(res))


async def track_task_on_hud(tab, task_name, category=None):
    """Clica no botão 'Rastrear na tela' (.gwt-track) apenas se ainda NÃO estiver rastreando."""
    safe_target = json.dumps(task_name)
    safe_category = json.dumps(category) if category else "null"
    js = f"""
    (() => {{
        const cards = Array.from(document.querySelectorAll('.gwt-card'));
        for (const card of cards) {{
            const nameEl = card.querySelector('.gwt-name');
            if (nameEl && nameEl.innerText.trim().toLowerCase() === ({safe_target} || '').toLowerCase()) {{
                if ({safe_category}) {{
                    const sec = card.closest('.gwb-grid')?.previousElementSibling;
                    const secTitle = sec ? (sec.querySelector('.gwt-sec-t')?.innerText || '') : '';
                    if ({safe_category} === 'semanal' && !secTitle.toLowerCase().includes('seman')) continue;
                    if ({safe_category} === 'diaria' && !secTitle.toLowerCase().includes('di')) continue;
                }}
                const trackBtn = card.querySelector('.gwt-track');
                if (trackBtn) {{ if (!trackBtn.classList.contains('on')) trackBtn.click(); return true; }}
            }}
        }}
        return false;
    }})()
    """
    await tab.execute_script(js)
    await asyncio.sleep(0.3)


async def process_guild_tasks(tab, on_message=None):
    """Rotina autônoma: entrega concluídas, retoma em andamento, lista novas.
    Itera pelas abas Diária e Semanal para cobrir todas as tasks."""
    if not await open_guild_tasks(tab):
        return False, "Não foi possível abrir o menu da Guild."

    all_tasks = []
    overview = {}
    # Lê Diária + Semanal
    for pill in ("daily", "weekly"):
        await _switch_guild_pill(tab, pill)
        data = await interact_with_guild_tasks(tab, action="read")
        if isinstance(data, dict):
            if not overview:
                overview = data.get("overview", {})
            all_tasks.extend(data.get("tasks", []))
        elif isinstance(data, list):
            all_tasks.extend(data)

    tasks = all_tasks
    if not tasks:
        await close_guild_modal(tab)
        return False, "Nenhuma task encontrada na tela."

    # 1. Entrega concluídas (precisa estar na aba correta para cada task)
    delivered = False
    for t in tasks:
        if t['is_completed'] and not t['disabled']:
            await _ensure_guild_pill(tab, t.get('category'))
            await interact_with_guild_tasks(tab, action="deliver", target_task_name=t['name'], target_category=t.get('category'))
            if on_message:
                cat_desc = f" ({t.get('category_label', '')})" if t.get('category_label') else ""
                await on_message(f"🎁 *Task Entregue!*{cat_desc}\nRecompensas coletadas em {t['name']}.")
            delivered = True
            await asyncio.sleep(1.5)

    if delivered:
        clear_active_guild_task()
        # Re-lê ambas abas
        all_tasks = []
        for pill in ("daily", "weekly"):
            await _switch_guild_pill(tab, pill)
            data = await interact_with_guild_tasks(tab, action="read")
            if isinstance(data, dict):
                all_tasks.extend(data.get("tasks", []))
            elif isinstance(data, list):
                all_tasks.extend(data)
        tasks = all_tasks

    # 2. Retoma em andamento
    tasks_in_progress = [t for t in tasks if t['is_in_progress']]
    if tasks_in_progress:
        t = tasks_in_progress[0]
        await _ensure_guild_pill(tab, t.get('category'))
        if not t['is_tracking']:
            await track_task_on_hud(tab, t['name'], t.get('category'))
        set_active_guild_task(t['name'], t.get('category'), t.get('hunt') or t['name'])
        await go_to_guild_task_hunt(tab, t['name'], t.get('category'))
        await asyncio.sleep(0.5)
        await close_guild_modal(tab)
        lvl = t.get('level') if t.get('level') is not None else (get_hunt_level(t.get('name', '')) or get_hunt_level(t.get('monsters', '')))
        lvl_str = f" [lvl {lvl}]" if lvl is not None else ""
        if on_message:
            cat_desc = f" ({t.get('category_label', '')})" if t.get('category_label') else ""
            await on_message(f"🔄 *Retomando Task em Andamento{cat_desc}!*\nLocal: {t['name']}{lvl_str} (Progresso: {t['progress_pct']}%)")
        return True, "recuperada"

    # 3. Disponíveis para aceitar
    available_tasks = [t for t in tasks if t['button'].lower() == 'aceitar' and not t['disabled']]
    await close_guild_modal(tab)

    if available_tasks:
        msg = "🏰 *Tasks da Guilda Disponíveis!*\n"
        rep = overview.get("reputation")
        decay = overview.get("decay_hint")
        if rep:
            msg += f"🤝 *Reputação:* {rep}"
            if decay and "cair em" in decay:
                time_decay = decay.split("cair em")[-1].strip().rstrip(".")
                msg += f" _(Queda em: {time_decay})_"
            msg += "\n"
        msg += "\n"
        emojis = {"facil": "🟢", "media": "🟡", "dificil": "🔴"}
        diarias = [t for t in available_tasks if t.get('category') == 'diaria']
        semanais = [t for t in available_tasks if t.get('category') == 'semanal']
        buttons = []
        def fmt(lst, title, reset_key):
            nonlocal msg
            if not lst: return
            r = overview.get(reset_key)
            msg += f"📅 *{title}*{' _(Reset em ' + r + ')_' if r else ''}:\n"
            for t in lst:
                emoji = emojis.get(t['difficulty'], "⚪")
                stars = f" {t['stars']}" if t.get('stars') else ""
                diff_label = t['difficulty'].capitalize()
                lvl = t.get('level') or get_hunt_level(t.get('name', '')) or get_hunt_level(t.get('monsters', ''))
                lvl_str = f" [lvl {lvl}]" if lvl else ""
                msg += f"{emoji} *{t['name']}*{stars} ({diff_label}){lvl_str}\n"
                if t.get('monsters'): msg += f"👾 _{t['monsters']}_\n"
                msg += f"🎯 {t['count_text']}\n"
                msg += f"💰 {t['pay_points']} pts | 🌟 {t['pay_exp']} exp | 🤝 {t['pay_rep']} rep\n\n"
                cat_code = t.get('category', 'diaria')
                cat_short = "Diária" if cat_code == "diaria" else "Semanal"
                buttons.append({"text": f"{emoji} {cat_short} {diff_label}{lvl_str}", "callback_data": f"task_{cat_code}_{t['difficulty']}"})
        fmt(diarias, "Diárias", "daily_reset")
        fmt(semanais, "Semanais", "weekly_reset")
        msg += "_Escolha qual deseja iniciar clicando em um dos botões:_"
        if on_message:
            import inspect
            if 'buttons' in inspect.signature(on_message).parameters:
                await on_message(msg, buttons=buttons)
            else:
                msg_txt = msg + "\n" + "\n".join(f"{b['text']} -> /task {b['callback_data'].replace('task_', '').replace('_', ' ')}" for b in buttons)
                await on_message(msg_txt)
        return True, "aguardando_escolha"

    if delivered: return True, "limite_atingido"
    return False, "nenhuma_nova"


async def accept_specific_task(tab, difficulty_choice, category=None, on_message=None):
    """Aceita task por dificuldade/categoria e inicia caçada via botão nativo."""
    if not await open_guild_tasks(tab):
        return False, "Não foi possível abrir o menu da Guild."

    data = await interact_with_guild_tasks(tab, action="read")
    if not data:
        await close_guild_modal(tab)
        return False, "Nenhuma task encontrada na tela."

    tasks = data.get("tasks", []) if isinstance(data, dict) else data
    clean_diff = difficulty_choice.lower().replace("á","a").replace("é","e").replace("í","i")

    target_task = None
    for t in tasks:
        if t['difficulty'] == clean_diff and (category is None or t.get('category') == category) and t['button'].lower() == 'aceitar' and not t['disabled']:
            target_task = t; break
    if not target_task and category is None:
        for t in tasks:
            if t['difficulty'] == clean_diff and t['button'].lower() == 'aceitar' and not t['disabled']:
                target_task = t; break

    if target_task:
        target_name = target_task['name']
        target_cat = target_task.get('category')
        cat_label = f" ({target_task.get('category_label', '')})" if target_task.get('category_label') else ""
        lvl = target_task.get('level') or get_hunt_level(target_name) or get_hunt_level(target_task.get('monsters', ''))
        lvl_str = f" [lvl {lvl}]" if lvl else ""

        await interact_with_guild_tasks(tab, action="accept", target_task_name=target_name, target_category=target_cat)
        set_active_guild_task(target_name, target_cat, target_name)
        if on_message: await on_message(f"📜 *Task Aceita{cat_label}:*\nIniciando caçada em {target_name}{lvl_str}...")

        went = False
        for _ in range(10):
            await asyncio.sleep(0.3)
            went = await go_to_guild_task_hunt(tab, target_name, target_cat)
            if went: break
        await asyncio.sleep(0.5)
        await close_guild_modal(tab)
        if not went:
            from baiaidle.hunts import change_hunt
            await change_hunt(tab, target_name)
        return True, f"Iniciando task{cat_label} em: {target_name}{lvl_str}"
    else:
        await close_guild_modal(tab)
        cat_desc = f" ({category})" if category else ""
        return False, f"Nenhuma task de nível '{difficulty_choice}'{cat_desc} disponível ou limite atingido."


async def get_tracked_task_progress(tab):
    """Lê a caixinha do HUD de task da Guilda (agora em #guildtask-overlay)."""
    js = """
    (() => {
        const ov = document.getElementById('guildtask-overlay');
        if (!ov || ov.classList.contains('hidden')) return JSON.stringify({ error: "Overlay oculto" });
        const rows = Array.from(ov.querySelectorAll('.gtk-row'));
        if (rows.length === 0) return JSON.stringify({ error: "Nenhuma task rastreada" });
        const r = rows[0];
        const nameEl = r.querySelector('.gtk-hunt-name');
        const countEl = r.querySelector('.gtk-count');
        if (!nameEl || !countEl) return JSON.stringify({ error: "Elementos não encontrados" });
        return JSON.stringify({ name: nameEl.innerText.trim(), count_text: countEl.innerText.trim() });
    })()
    """
    result = await tab.execute_script(js)
    data = parse_json_result(result)
    if not data or "error" in data:
        return None
    try:
        cur, maxv = data["count_text"].split('/')
        current = int(cur.replace('.', '').strip())
        max_k = int(maxv.replace('.', '').strip())
        name = data["name"]
        info = get_hunt_info(name)
        if info and info.get("name"): name = info["name"]; lvl = info.get("level")
        else: lvl = get_hunt_level(name)
        return {"name": name, "level": lvl, "current": current, "max": max_k, "finished": current >= max_k}
    except Exception:
        return None


async def auto_select_best_guild_task(tab, avg_char_level: int, on_message=None):
    """Seleção autônoma: Semanais -> Diárias, Difícil -> Média -> Fácil, level compatível."""
    if not await open_guild_tasks(tab):
        return False, "Não foi possível abrir o menu da Guild."

    data = await read_guild_tasks_all(tab)
    if not data:
        await close_guild_modal(tab)
        return False, "Nenhuma task encontrada na tela da Guilda."

    tasks = data.get("tasks", []) if isinstance(data, dict) else data

    # 1. Entrega concluídas
    delivered = False
    for t in tasks:
        if t['is_completed'] and not t['disabled']:
            await _ensure_guild_pill(tab, t.get('category'))
            await interact_with_guild_tasks(tab, action="deliver", target_task_name=t['name'], target_category=t.get('category'))
            if on_message:
                cat = f" ({t.get('category_label', '')})" if t.get('category_label') else ""
                await on_message(f"🎁 *Task Entregue!*{cat}\nRecompensas coletadas em {t['name']}.")
            delivered = True
            await asyncio.sleep(1.5)

    if delivered:
        clear_active_guild_task()
        data = await read_guild_tasks_all(tab)
        tasks = data.get("tasks", []) if isinstance(data, dict) else data

    # 2. Retoma em andamento
    in_prog = [t for t in tasks if t['is_in_progress']]
    if in_prog:
        t = in_prog[0]
        await _ensure_guild_pill(tab, t.get('category'))
        if not t['is_tracking']: await track_task_on_hud(tab, t['name'], t.get('category'))
        set_active_guild_task(t['name'], t.get('category'), t.get('hunt') or t['name'])
        await go_to_guild_task_hunt(tab, t['name'], t.get('category'))
        await asyncio.sleep(0.5)
        await close_guild_modal(tab)
        lvl = t.get('level') or get_hunt_level(t.get('name', '')) or get_hunt_level(t.get('monsters', ''))
        if on_message: await on_message(f"🔄 *Retomando Task em Andamento!*\nLocal: {t['name']} [lvl {lvl}] (Progresso: {t['progress_pct']}%)")
        return True, "recuperada"

    # 3. Disponíveis
    avail = [t for t in tasks if t['button'].lower() == 'aceitar' and not t['disabled']]
    if not avail:
        await close_guild_modal(tab)
        return True, "finalizado"

    # 4. Ordem: Semanais -> Diárias; Difícil -> Média -> Fácil
    cat_order = ["semanal", "diaria"]
    diff_order = ["dificil", "media", "facil"]
    chosen = None
    for cat in cat_order:
        cat_ts = [t for t in avail if t.get("category") == cat]
        if not cat_ts: continue
        for diff in diff_order:
            cand = next((t for t in cat_ts if t.get("difficulty") == diff), None)
            if cand:
                hl = cand.get("level") or get_hunt_level(cand.get("name", "")) or get_hunt_level(cand.get("monsters", ""))
                if hl is None or hl <= avg_char_level:
                    chosen = cand; break
                else:
                    print(f"[AutoGuild] {cand['name']} ({cat} {diff}) ignorada: lvl {hl} > party {avg_char_level}")
        if chosen: break

    if chosen:
        target_name = chosen["name"]
        target_cat = chosen.get("category")
        diff = chosen.get("difficulty", "")
        hl = chosen.get("level")
        cat_label = chosen.get("category_label") or target_cat.capitalize()
        if on_message:
            await on_message(f"🤖 *AutoGuild:* Selecionando {cat_label} *{target_name}* ({diff.capitalize()}){' [lvl '+str(hl)+']' if hl else ''}.\n📊 Nível médio da Party: `{avg_char_level}`.")
        await _ensure_guild_pill(tab, target_cat)
        await interact_with_guild_tasks(tab, action="accept", target_task_name=target_name, target_category=target_cat)
        set_active_guild_task(target_name, target_cat, target_name)
        went = False
        for _ in range(10):
            await asyncio.sleep(0.3)
            went = await go_to_guild_task_hunt(tab, target_name, target_cat)
            if went: break
        await asyncio.sleep(0.5)
        await close_guild_modal(tab)
        if not went:
            from baiaidle.hunts import change_hunt
            await change_hunt(tab, target_name)
        return True, f"Iniciando task {cat_label} em: {target_name}{' [lvl '+str(hl)+']' if hl else ''}"
    else:
        await close_guild_modal(tab)
        msg = f"⚠️ *AutoGuild:* Nenhuma task compatível com o nível médio ({avg_char_level})."
        if on_message: await on_message(msg)
        return False, "nenhuma_compativel"