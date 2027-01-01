#!/bin/sh
# Запускает все проверки (без сети, на синтетических свечах и подменах Bybit/Telegram/Yahoo).
# Из папки проекта: sh tests/run_tests.sh   Каждый тест печатает PASS/FAIL и в конце «ALL OK».
cd "$(dirname "$0")" || exit 1
bad=0
for f in test_trader test_journal test_paper test_trade_menu test_demo_menu test_bot_new test_closed test_auto \
         test_mode_results test_max_timing test_exit_remind test_expiry_menu test_clean_mode test_analysis_menu test_bybit_demo test_breakdown test_timeframe test_backtest_long test_backtest_rules test_ai test_martin test_setups test_mtf loop_check; do
    out=$(python3 -I "$f.py" 2>&1)
    code=$?
    pass=$(printf '%s\n' "$out" | grep -c '^PASS')
    fail=$(printf '%s\n' "$out" | grep -c '^FAIL')
    if [ "$code" -eq 0 ] && [ "$fail" -eq 0 ]; then echo "OK    $f ($pass проверок)"; else echo "ОШИБКА $f (exit=$code, PASS=$pass, FAIL=$fail)"; bad=1; fi
done
[ "$bad" -eq 0 ] && echo "ВСЕ ТЕСТЫ ПРОШЛИ" || echo "ЕСТЬ ОШИБКИ"
exit $bad
