#!/data/data/com.termux/files/usr/bin/sh
# Автозапуск бота после перезагрузки телефона (нужно приложение Termux:Boot).
# Установка (один раз, команды без кавычек):
#   mkdir -p ~/.termux/boot
#   cp ~/bot/termux-boot.sh ~/.termux/boot/start-bot.sh
#   chmod +x ~/.termux/boot/start-bot.sh
# Если бот уже запущен в tmux-сессии bot, второй раз он не стартует (иначе Telegram выдаст ошибку 409).

export PATH=/data/data/com.termux/files/usr/bin:$PATH
BOT=${BOT_DIR:-${HOME:-/data/data/com.termux/files/home}/bot}

termux-wake-lock            # не даёт Android усыпить Termux
sleep 15                    # дать телефону подключиться к интернету

if tmux has-session -t bot 2>/dev/null; then
    exit 0
fi
if [ -x "$BOT/run.sh" ]; then
    tmux new-session -d -s bot "$BOT/run.sh"
else
    tmux new-session -d -s bot "cd $BOT && python main.py"
fi
