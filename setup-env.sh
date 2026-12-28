#!/data/data/com.termux/files/usr/bin/sh
# Вписывает новый токен бота и ключ Gemini в .env без редактора и перезапускает бота:
#   cd ~/bot && git pull origin main && sh setup-env.sh
# Остальные настройки сохраняются, повторы строк убираются.
cd "$(dirname "$0")" || exit 1

clean() { printf '%s' "$1" | sed 's/\x1b\[20[01]~//g' | LC_ALL=C tr -cd 'A-Za-z0-9_.:=-'; }

printf 'Вставьте токен бота и нажмите Enter: '
read -r T
T=$(clean "$T"); T=${T#BOT_TOKEN=}
# токен мог вставиться двумя строками: пока после двоеточия меньше 35 знаков, дочитываем
while :; do
    case "$T" in [0-9]*:*) ;; *) break ;; esac
    rest=${T#*:}
    [ "${#rest}" -ge 35 ] && break
    read -r more || break
    more=$(clean "$more")
    [ -n "$more" ] || break
    T=$T$more
done
rest=${T#*:}
case "$T" in
    [0-9]*:*) [ "${#rest}" -ge 35 ] ;;
    *) false ;;
esac || { echo "Токен неполный или это не токен. Ничего не изменено, запустите ещё раз."; exit 1; }


# спрашиваем у Telegram, настоящий ли токен, до сохранения
BOT_TOKEN_CHECK=$T python3 - <<'PY'
import json, os, sys, urllib.error, urllib.request
api = os.environ.get("SETUP_API", "https://api.telegram.org")
try:
    with urllib.request.urlopen(f"{api}/bot{os.environ['BOT_TOKEN_CHECK']}/getMe", timeout=20) as r:
        print("\nТокен принят, это бот @" + json.load(r)["result"]["username"])
except urllib.error.HTTPError as e:
    sys.exit(1 if e.code in (401, 404) else 0)
except Exception:
    print("\nНе удалось проверить токен (нет связи), сохраняю без проверки.")
PY
if [ $? -ne 0 ]; then
    echo "Telegram НЕ принимает этот токен. Ничего не изменено."
    echo "Скопируйте токен заново в @BotFather (/mybots -> ваш бот -> API Token) и запустите ещё раз."
    exit 1
fi

printf '\nВставьте ключ Gemini (начинается с AQ. или AIza; если нет, просто Enter): '
read -r G
G=$(clean "$G"); G=${G#GEMINI_API_KEY=}
case "$G" in
    "") ;;
    AQ.*|AIza*) [ "${#G}" -ge 30 ] ;;
    *) false ;;
esac || { echo "Это не похоже на ключ Gemini. Ничего не изменено, запустите ещё раз."; exit 1; }

umask 077
touch .env
{
    echo "BOT_TOKEN=$T"
    # прочие строки: по одной на каждое имя, первая главная (так читает и бот)
    awk -F= -v g="$G" '/^[A-Za-z_]+=/ && $1 != "BOT_TOKEN" && !seen[$1]++ {
        if (g != "" && ($1 == "GEMINI_API_KEY" || $1 == "AI_AUTO")) next
        print
    }' .env
    if [ -n "$G" ]; then
        echo "GEMINI_API_KEY=$G"
        echo "AI_AUTO=1"
    fi
} > .env.new && mv .env.new .env && echo "Настройки сохранены." || exit 1

[ -n "$SETUP_NO_RESTART" ] || sh restart-bot.sh
