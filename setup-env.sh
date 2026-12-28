#!/data/data/com.termux/files/usr/bin/sh
# Вписывает новый токен бота и ключ Gemini в .env без редактора и перезапускает бота:
#   cd ~/bot && git pull origin main && sh setup-env.sh
# Остальные настройки сохраняются, повторы строк убираются.
cd "$(dirname "$0")" || exit 1

printf 'Вставьте токен бота и нажмите Enter: '
read -r T
printf 'Вставьте ключ Gemini (если нет, просто Enter): '
read -r G
T=$(printf '%s' "$T" | tr -d '[:space:]')
G=$(printf '%s' "$G" | tr -d '[:space:]')

case "$T" in
    [0-9]*:?*) ;;
    *) echo "Это не похоже на токен (цифры, двоеточие, буквы). Ничего не изменено."; exit 1 ;;
esac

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
