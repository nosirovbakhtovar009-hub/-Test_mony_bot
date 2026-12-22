#!/data/data/com.termux/files/usr/bin/sh
# Перезапуск бота одной командой: останавливает ВСЕ копии (другое окно, tmux, зависший процесс)
# и запускает одну, в tmux-сессии bot. Так Telegram не выдаёт ошибку «бот уже запущен в другом месте».
#
# Обновить бота и перезапустить (всегда одной строкой, без кавычек):
#   cd ~/bot && git pull origin main && sh restart-bot.sh
#
# Запускайте в обычном окне Termux, не внутри tmux. Если окно занято ботом, остановите его: кнопка CTRL, потом c
# (два раза, второй раз сразу после строки «restart in 5 sec»).

export PATH=/data/data/com.termux/files/usr/bin:$PATH
BOT=${BOT_DIR:-${HOME:-/data/data/com.termux/files/home}/bot}

if [ -n "$TMUX" ]; then
    echo "Вы сейчас внутри tmux. Выйдите из него (кнопка CTRL, потом b, потом d) и запустите скрипт снова."
    exit 1
fi
cd "$BOT" || { echo "Не найдена папка $BOT"; exit 1; }

echo "Останавливаю все копии бота..."
tmux kill-session -t bot 2>/dev/null
pkill -f run.sh 2>/dev/null
pkill -f main.py 2>/dev/null
waited=0
while pgrep -f main.py >/dev/null 2>&1 && [ "$waited" -lt 10 ]; do
    sleep 1
    waited=$((waited + 1))
done
if pgrep -f main.py >/dev/null 2>&1; then
    pkill -9 -f main.py 2>/dev/null     # не остановился сам — добиваем
    sleep 1
fi

echo "Запускаю одну копию..."
if [ -x "$BOT/run.sh" ]; then
    tmux new-session -d -s bot "$BOT/run.sh"
else
    tmux new-session -d -s bot "cd $BOT && python main.py"
fi
sleep 2

if tmux has-session -t bot 2>/dev/null; then
    echo "Готово: бот запущен одной копией (tmux, сессия bot)."
    tmux ls
    echo "Посмотреть, что пишет бот: tmux attach -t bot"
    echo "Выйти, не останавливая бота: кнопка CTRL, потом b, потом d."
    echo "Если в первые полминуты мелькнёт «уже запущен в другом месте», это Telegram ещё закрывает старое соединение: подождите минуту."
else
    echo "Не удалось запустить бота. Пришлите скриншот этого экрана."
    exit 1
fi
