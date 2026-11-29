Модель угроз: Claude Code (Agent SDK, без интерфейса, запуск с телефона или из приложения) правит файлы и выполняет команды в репозиториях ~/projects на этом ПК. Я только читал файлы и запускал команды проверки, ничего не менял.

ГЛАВНЫЙ ВЫВОД. Список разрешённых команд Bash границей не служит. test_cmd, pytest (conftest.py), npm/pnpm-скрипты, make и python исполняют произвольный код из репозитория. Одной разрешённой команды «pytest» хватает, чтобы прочитать ~/.ssh, выполнить `gh auth token` или достучаться до docker.sock (пользователь hatboy в группе docker, это равно root). Настоящих границ пять:
(1) песочница ОС: bwrap здесь работает, проверено;
(2) чистое окружение: сейчас SDK передаёт CLI весь os.environ ядра, а config.py:12 подгружает туда .env со всеми ключами;
(3) отдельный git worktree на каждый запуск, а не основная рабочая копия;
(4) commit, push, PR, deploy и установку пакетов делает само ядро фиксированными командами и только после «да» владельца; агенту эти действия недоступны вовсе;
(5) запуск только от владельца и только из приложения или Telegram.

УГРОЗЫ И ЗАЩИТЫ

1) Кто запускает. /chat разрешён только владельцу (api.py:306-312). Но в Telegram каждый id из TELEGRAM_ALLOWED_IDS считается владельцем (telegram_bot.py:45), и голос тоже идёт как владелец (voice.py:53, 281-282 → router.py:377, delegate → brain.ask). Значит, гость, телевизор или YouTube у микрофона могут поручить правку кода. Защита:
- голосом запуск не стартует;
- из приложения или Telegram сначала карточка подтверждения «Запустить Claude Code в <repo>: <задача>, потолок $X»;
- жильцам и простому профилю запуск недоступен: у них и так нет /chat, а подтверждения видит только владелец (api.py:642-646).

2) Подмена реестра и выход за пределы репозитория. Brain правит заметки 10_Projects через Edit без подтверждения: подтверждение нужно только для Write целиком (agent.py:34, 253-260). Значит, внедрённый в промпт текст может подменить local_path, test_cmd, deploy или сбросить sensitive. registry.py:31-40 отдаёт frontmatter как есть, без проверки. Защита:
- local_path берётся только из разрешённого корня (например JARVIS_CODE_ROOTS=~/projects);
- realpath(local_path) должен лежать внутри корня, быть git-репозиторием и не быть symlink;
- test_cmd и deploy показываются в карточке подтверждения дословно; при любом изменении — повторное «да» (по хэшу);
- add_dirs=[] (types.py:2488), cwd = worktree.
В PreToolUse для Read/Edit/Write/Glob/Grep — та же проверка, что check_path (agent.py:230-245): resolve() плюс is_relative_to(worktree). Она уже защищает от symlink и ../. Дополнительно запретить .git/, .env*, *.pem, id_*, .claude/, .mcp.json, а .github/workflows/ — только с подтверждением, потому что у токена gh есть scope workflow. Read и Edit — инструменты CLI, на них bwrap не распространяется, поэтому хук и правила deny обязательны.

3) Секреты.
- .env ядра: ANTHROPIC_API_KEY, JARVIS_API_TOKEN, TELEGRAM_BOT_TOKEN, GITHUB_TOKEN, HASS_TOKEN, NOTION_TOKEN, NTFY_TOKEN, YANDEX_SPEECHKIT_API_KEY. Сейчас они наследуются: subprocess_cli.py:764-769 берёт os.environ, а options.env умеет только перекрыть значение, не удалить ключ.
- На диске: ~/.ssh/id_ed25519, ~/.claude/.credentials.json, токен gh в keyring (достаётся через D-Bus), ~/.local/share/keyrings, data/settings.json и data/jarvis.db.
- В репозиториях: SilverInstaEye/session.json и accaunt_*.txt, tts-worker/.env, а clone_voice и Whisper — личные записи.
Защита:
- cli_path (types.py:2469) указывает на обёртку `env -i PATH=… HOME=… LANG=… ANTHROPIC_API_KEY=…` плюс CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1 (строка есть в bundled CLI и требует bwrap);
- либо options.env, где каждый ключ .env задан как "";
- sandbox.filesystem.denyRead: ~/.ssh, ~/.config/gh, ~/.claude, ~/.local/share/keyrings, ~/.local/share/jarvis, ~/projects/*/.env, ~/projects/jarvis/{data,vault}, ~/.config/systemd. Ключи filesystem.denyRead/allowRead/allowWrite есть в CLI, но не в SDK TypedDict, — проверить, что доходят. Плюс те же правила Read(...) deny в settings;
- сильнее: внешний bwrap в обёртке cli_path с tmpfs вместо $HOME и bind только worktree и CLI.

4) Сеть и утечки. Каналы: curl, wget, git push на другой remote, gh api / gh gist (scopes gist, repo, workflow, admin на 4 публичных репозитория), запросы к локальным службам — HA на 0.0.0.0:8123, litellm на 0.0.0.0:4000, postgres :5432, jarvis :8010, docker.sock. Защита:
- sandbox: enabled, allowUnsandboxedCommands=False, excludedCommands=[] (git не исключать!), failIfUnavailable=True, network.allowedDomains=[] (на шаг установки пакетов только pypi.org, files.pythonhosted.org, registry.npmjs.org — после «да»), allowUnixSockets=[] (закрывает docker.sock и D-Bus/keyring), allowLocalBinding=False;
- tools без WebFetch, WebSearch и Task; mcp_servers={} и strict_mcp_config=True;
- GitHub MCP из Brain коду не передавать.

5) Разрушительные команды. rm -rf, git reset --hard, clean -fdx, checkout --, rebase, filter-branch, update-ref, push --force. Основная рабочая копия jarvis грязная (28 изменений на ветке profiles), в tts-worker проиндексировано 44179 записей. Защита:
- только worktree на каждый запуск в ~/.local/share/jarvis/runs/<id> на ветке jarvis/<id> от origin/<default_branch>;
- запись песочницы только в worktree; общий .git основного репозитория (hooks, config) лежит вне него — запись туда блокирует sandbox;
- enable_file_checkpointing (types.py:2769);
- хук отклоняет команды git, меняющие состояние или remote (commit, push, reset, clean, rebase, remote, config, worktree, gh), лишь как вторая линия защиты.

6) Долгие и фоновые процессы, ресурсы. Защита:
- CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1, BASH_DEFAULT_TIMEOUT_MS / BASH_MAX_TIMEOUT_MS;
- CLI запускается через `systemd-run --user --scope -p MemoryMax=… -p CPUQuota=… -p TasksMax=… -p RuntimeMaxSec=…` (у jarvis-core.service лимитов нет);
- общий тайм-аут хода asyncio.wait_for, отмена из приложения, убийство всей группы процессов, проверка свободного места на диске.

7) Расход. Отдельно max_budget_usd (около $2) и max_turns на запуск, task_budget, дневной потолок в store. SDK отдаёт цену нарастающим итогом, считать как в agent.py:533-536. По образцу browser.py:303-318: setting_sources=[], отдельные опции, extra_args no-session-persistence.

8) Параллельные запуски. Блокировка в Brain — на пользователя (agent.py:515), а не на репозиторий. Нужна блокировка по realpath репозитория плюс глобальный предел (1–2). Запуск фоновой задачей вне блокировки Brain. Подтверждения commit и push — после хода, а не внутри PreToolUse: хук ждёт до 330 с (agent.py:484), а confirm.ask — до 300 с с отказом по умолчанию (confirm.py:38-57). Иначе запуск держит весь ассистент.

9) Изменение самого ядра. jarvis-core.service работает прямо из ~/projects/jarvis (WorkingDirectory). Запись в jarvis/*.py, vault/ (policies.md, 10_Projects, 50_Scenarios — в обход scenario_save), data/jarvis.db (access_users), data/settings.json (перекрывает .env при старте, config.py:13; там HASS_MCP_PATH, TELEGRAM_ALLOWED_IDS, JARVIS_OPEN_ROOTS) или .env означает повышение прав и закрепление в системе. Там же .claude/settings.local.json с Read(//home/hatboy/**), Bash(git clone *), curl. Защита:
- только worktree: vault/, data/ и .env игнорируются git (.gitignore:2-4) и в worktree не попадают;
- setting_sources=[];
- никакого автоперезапуска и /settings/restart после запуска;
- merge делает только владелец;
- правки auth/confirm/agent/api показывать в diff отдельным блоком.

10) sensitive: true. Сейчас это только метка в промпте (registry.py:51). Для кода:
- запуск только после «да»;
- сеть никогда;
- denyRead файлов данных (*.db, *.sqlite, dumps, fixtures, *.csv);
- diff на commit проверять сканером секретов и персональных данных;
- в первой версии такие репозитории можно вообще запретить.

ЧТО ДЕЛАЕТ ЯДРО И ТОЛЬКО ПОСЛЕ «ДА» ВЛАДЕЛЬЦА
- commit: показать diff --stat и diff, проверить секреты и имена .env*/venv/*.wav/>N МБ; выполнить `git -c core.hooksPath=/dev/null commit --no-verify` с явным списком файлов, без -A.
- push: только `git push origin jarvis/<id>`, без --force, не в default_branch, только если URL origin совпадает с repo из реестра и у argokz есть WRITE/ADMIN.
- PR: `gh pr create` с фиксированными аргументами; в чужие upstream-репозитории (SadTalker, SilverInstaEye) не создавать.
- deploy: всегда «да» — и prod, и staging в первой версии.
- Установка пакетов и любой сетевой шаг, правка .github/workflows, а также старт запуска в sensitive-репозитории или в jarvis.

Под вопросом (проверить на практике):
- доходят ли sandbox.filesystem.* до CLI через SDK;
- применяется ли --settings при setting_sources=[]: по types.py это слой «flag settings», должен применяться;
- что именно вычищает CLAUDE_CODE_SUBPROCESS_ENV_SCRUB;
- работает ли вложенный bwrap, если ставить внешний bwrap.

FACTS:
- bubblewrap 0.9.0 установлен (/usr/bin/bwrap, не setuid), socat есть; тестовый запуск bwrap с --unshare-net/--unshare-pid и --unshare-user прошёл, несмотря на kernel.apparmor_restrict_unprivileged_userns=1 (есть профиль AppArmor unprivileged_userns) (/usr/bin/bwrap, /usr/bin/socat, /etc/apparmor.d/unprivileged_userns)
- git 2.43.0. gh: вход argokz через keyring, протокол https, scopes: gist, read:org, repo, workflow. Git берёт учётные данные через gh auth git-credential; ~/.git-credentials нет; hosts.yml 80 байт (0600), сам токен в keyring (gh auth status; git config --global; ~/.config/gh/hosts.yml)
- Секреты на диске: ~/.ssh/id_ed25519 (0600), ~/.claude/.credentials.json (0600), ~/.local/share/keyrings/login.keyring, ~/projects/jarvis/.env (0600) с ключами ANTHROPIC_API_KEY, JARVIS_API_TOKEN, TELEGRAM_BOT_TOKEN, GITHUB_TOKEN, HASS_TOKEN, NOTION_TOKEN, NTFY_TOKEN, YANDEX_SPEECHKIT_API_KEY (значения не печатались) (~/.ssh, ~/.claude, ~/.local/share/keyrings, /home/hatboy/projects/jarvis/.env)
- hatboy в группах docker (984) и sudo (sudo требует пароль). docker.sock root:docker 0660 → доступ к docker = root. Контейнеры: homeassistant, localnexus-{whisper,llm,embed,litellm,db} (id; /var/run/docker.sock; docker ps)
- Home Assistant слушает 0.0.0.0:8123 и [::]:8123, а не только 127.0.0.1. Ещё 0.0.0.0:4000 (litellm), 7070, 8090, 35931, *:3389 (RDP), *:18555; 127.0.0.1: 5432 (postgres), 8000, 8010 (jarvis), 5006/5007 (stt/tts); tailscale 100.109.23.90:443 (ss -ltn)
- jarvis: ветка profiles, 28 незакоммиченных изменений, origin github.com/argokz/jarvis (PUBLIC, ADMIN); worktree только основной (/home/hatboy/projects/jarvis)
- tts-worker: main, в индексе 44179 записей, включая .env (не в .gitignore) и venv/ (44159 файлов); origin argokz/tts-worker PUBLIC ADMIN. Любой commit+push опубликует секреты (/home/hatboy/projects/tts-worker (git status --short, git diff --cached --stat))
- SilverInstaEye: неотслеживаемые session.json и accaunt_ainuj45lo.txt, похоже на учётные данные Instagram; origin silverxpymaster/SilverInstaEye (чужой, READ). SadTalker: 4 правки, origin OpenTalker/SadTalker (upstream, READ) (/home/hatboy/projects/SilverInstaEye, /home/hatboy/projects/SadTalker)
- local_nexus_llm (ветка cursor/linux-native-llm-a0bf) и voice_gemini (origin argokz/ai_aliya) чистые, PUBLIC ADMIN. Не git-репозитории: clone_voice (wav голоса, API_KEYS_SETUP.md), Whisper (записи звонков с именами), каталог ' nexus' с ведущим пробелом в имени (пустой) (/home/hatboy/projects/*)
- Своих git hooks ни в одном репозитории нет; venv в tts-worker и voice_gemini содержат symlink на системный python (lib64, bin/python3) (<repo>/.git/hooks, <repo>/venv)
- SDK передаёт CLI весь os.environ родителя; options.env только перекрывает значения, удалить ключ нельзя (jarvis/.venv/lib/python3.15/site-packages/claude_agent_sdk/_internal/transport/subprocess_cli.py:764-769)
- Ядро грузит .env в os.environ при импорте, затем data/settings.json перекрывает .env (в том числе HASS_MCP_PATH, TELEGRAM_ALLOWED_IDS, JARVIS_OPEN_ROOTS и токены) (jarvis/config.py:12-13; jarvis/overrides.py (Field list), :124 apply)
- SDK: sandbox сливается в --settings JSON; add_dirs, env, cli_path, sandbox, enable_file_checkpointing, task_budget есть. В SandboxSettings TypedDict есть enabled/autoAllowBashIfSandboxed/excludedCommands/allowUnsandboxedCommands/network/ignoreViolations, но нет filesystem (subprocess_cli.py:451-472, 611-613; types.py:1113-1170, 2469, 2488, 2494, 2705, 2769, 2804)
- SDK использует bundled CLI 2.1.325 раньше, чем PATH/nvm. В бинарнике есть строки sandbox.filesystem allowWrite/denyWrite/denyRead/allowRead, failIfUnavailable, CLAUDE_CODE_SUBPROCESS_ENV_SCRUB (требует bubblewrap), BASH_DEFAULT_TIMEOUT_MS, BASH_MAX_TIMEOUT_MS, CLAUDE_CODE_DISABLE_BACKGROUND_TASKS (claude_agent_sdk/_bundled/claude, _bundled/claude.version; subprocess_cli.py:272-277)
- Brain: cwd=vault, tools только Read/Glob/Grep/Write/Edit, setting_sources=[], strict_mcp_config, хук PreToolUse с timeout=330, max_turns и max_budget_usd из настроек (по умолчанию 30 и $1.0) (jarvis/agent.py:29, 468-490; jarvis/config.py:32-33)
- check_path делает resolve() (symlink и ../ обрабатываются) и is_relative_to(vault); needs_confirm срабатывает только на Write целиком в 10_Projects/20_Areas/30_Decisions, а Edit заметки проекта идёт без подтверждения (jarvis/agent.py:34, 230-245, 253-260)
- Реестр отдаёт frontmatter без проверки; sensitive — лишь метка [SENSITIVE] в промпте. В шаблоне local_path (пример D:/ — путь Windows), test_cmd (строка shell), deploy (gh workflow run), deploy_policy staging_auto_prod_confirm, sensitive (jarvis/registry.py:31-40, 51; jarvis/vault_template/10_Projects/_template.md:6-13)
- Образец изолированного под-агента: tools=[], allowed/disallowed, strict_mcp_config, setting_sources=[], max_turns, max_budget_usd, extra_args no-session-persistence, Lock на одно поручение (jarvis/browser.py:280, 303-318)
- Подтверждения: при тайм-ауте (300 с) ответ «нет»; details обрезаются до 2000 знаков; события confirm видит только владелец; решают /confirmations (только владелец) и Telegram-кнопки любого id из TELEGRAM_ALLOWED_IDS (jarvis/confirm.py:38-65; jarvis/api.py:341-345, 639-646; jarvis/telegram_bot.py:50-54)
- Кто считается владельцем: /chat — только токен владельца; Telegram — каждый разрешённый id; голос — всегда владелец (через router delegate → brain.ask) (jarvis/api.py:306-312; jarvis/telegram_bot.py:38-39, 45; jarvis/voice.py:53, 281-282; jarvis/router.py:375-377)
- Блокировка Brain — на пользователя, не на репозиторий; ход, ожидающий подтверждения в хуке, держит весь ассистент владельца (jarvis/agent.py:275, 515)
- jarvis-core.service запускается из ~/projects/jarvis без лимитов ресурсов; /settings/restart перезапускает его через systemctl --user (~/.config/systemd/user/jarvis-core.service; jarvis/api.py:492-511)
- В репозитории jarvis лежит неотслеживаемый .claude/settings.local.json с allow Read(//home/hatboy/**), Bash(git clone *), git remote/fetch/checkout, curl — подхватится, если setting_sources включит local/project (/home/hatboy/projects/jarvis/.claude/settings.local.json)
- .gitignore jarvis исключает .env, data/, vault/, .venv/, поэтому их нет в git worktree. CI .github/workflows/tests.yml запускается на push и pull_request, а у токена gh есть scope workflow (/home/hatboy/projects/jarvis/.gitignore:1-4; .github/workflows/tests.yml:5-7)
- Реестр в vault пуст (только _template.md); в плане «Работа с кодом» (ветка, правка, тесты, PR — всё с подтверждением) стоит размером Б (/home/hatboy/projects/jarvis/vault/10_Projects; docs/plan.md:164)

RISKS:
- Список разрешённых команд Bash не граница: test_cmd/pytest/npm-скрипты исполняют произвольный код репозитория. Без bwrap-песочницы с allowUnsandboxedCommands=False и failIfUnavailable=True доступны docker.sock (root), gh auth token через D-Bus/keyring, ~/.ssh и ~/.claude/.credentials.json
- Все секреты .env ядра (ANTHROPIC_API_KEY, HASS_TOKEN, TELEGRAM_BOT_TOKEN, GITHUB_TOKEN и др.) попадают в окружение Bash: subprocess_cli.py:764-769 наследует os.environ, config.py:12 грузит .env; options.env не умеет удалять ключи
- tts-worker (публичный репозиторий): .env и 44k файлов venv/ уже в индексе. Любой commit в основной рабочей копии плюс push опубликует секреты; commit только явным списком файлов из worktree и со сканером секретов
- Голос и любой Telegram id из TELEGRAM_ALLOWED_IDS идут как владелец (voice.py:53, telegram_bot.py:45): посторонний у микрофона или TV-реклама может инициировать запуск кода; запуск голосом нужно запретить или подтверждать в приложении
- Подмена реестра: Edit заметок 10_Projects проходит без подтверждения (agent.py:253-260), значит local_path/test_cmd/deploy/sensitive может переписать внедрённый текст из браузера или заметок; нужен разрешённый корень и подтверждение test_cmd/deploy по хэшу
- Изменение ядра: запуск в основной копии jarvis даёт запись в vault/policies.md, data/settings.json (перекрывает .env, в т.ч. TELEGRAM_ALLOWED_IDS, HASS_MCP_PATH), data/jarvis.db (access_users) и jarvis/*.py, которые служба подхватит после перезапуска
- Основная копия jarvis грязная (28 изменений): git reset/clean/checkout в ней уничтожат незакоммиченную работу владельца; обязателен worktree на каждый запуск
- Read/Edit/Write — инструменты CLI вне bwrap: песочница их не ограничивает, нужны правила Read/Edit deny и проверка resolve()+is_relative_to(worktree) в PreToolUse
- Ожидание подтверждения внутри PreToolUse держит блокировку Brain владельца (agent.py:515) до 330 с; commit, push и PR надо делать после хода, отдельными шагами ядра
- Не проверено: доходят ли ключи sandbox.filesystem.* (их нет в SDK TypedDict, но они есть в CLI) до bundled CLI 2.1.325, и что именно вычищает CLAUDE_CODE_SUBPROCESS_ENV_SCRUB — проверить пробным запуском (cat ~/.ssh/... и env из Bash должны упасть)
- HA, litellm, порты 7070 и 8090 слушают 0.0.0.0, а не 127.0.0.1: без сетевой изоляции песочницы агент достанет их по LAN- или tailscale-адресу
- Апстримы SadTalker и SilverInstaEye — чужие репозитории (READ): PR туда — публичное действие от имени владельца; запретить или требовать отдельного подтверждения
- Каталоги не под git (clone_voice, Whisper, ' nexus' с пробелом в имени) не дают отката, а в Whisper лежат записи звонков: запуск в них нужно запретить
- Расход: сейчас потолок только на ход Brain ($1, 30 ходов); у запуска кода нужен свой max_budget_usd, max_turns, общий тайм-аут, дневной потолок и не больше одного запуска на репозиторий; цена в SDK — нарастающим итогом