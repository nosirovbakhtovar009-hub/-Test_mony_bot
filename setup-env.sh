#!/data/data/com.termux/files/usr/bin/sh
# Вписывает новый токен бота и ключ Gemini в .env без редактора и перезапускает бота:
#   cd ~/bot && git pull origin main && sh setup-env.sh
# Остальные настройки сохраняются, повторы строк убираются.
cd "$(dirname "$0")" || exit 1

clean() { printf '%s' "$1" | tr -d '[:space:]'; }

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
