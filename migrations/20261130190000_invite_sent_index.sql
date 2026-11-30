-- Индекс для счёта ушедших инвайтов по времени (2026-11-30)
--
-- ЗАЧЕМ. Прод (2 ядра) стоял под нагрузкой 8–15, и главным потребителем базы
-- оказался круг отправки инвайтов: дневной потолок (`round_day_count`) и темп
-- отправки (`invite.py`, `per_five`) — 1331 + 1246 секунд базы за 35 минут.
-- Таблица `invite` держит ~47 тысяч строк (≈8 тысяч в час, чистка через 6 ч), а
-- имеющиеся индексы (`site_id, status, created_at` и `…, tried_at`) по `sent_at`
-- не помогают: каждый подсчёт перебирал все ушедшие строки сайта.
--
-- ЧТО. Индекс `(site_id, status, sent_at)`. Вместе с правкой слоя
-- (`round_day.py`: диапазон по чистому `sent_at` вместо `DATE(sent_at + …)`)
-- оба подсчёта становятся поиском по индексу.
--
-- ⚠ Защитой от повтора — проверка наличия индекса: миграцию можно прогнать
-- руками до выкладки, и второй `ADD KEY` уронил бы её.

SET @index_exists = (SELECT COUNT(DISTINCT `INDEX_NAME`) FROM `information_schema`.`STATISTICS`
              WHERE `TABLE_SCHEMA` = DATABASE()
                AND `TABLE_NAME` = 'invite'
                AND `INDEX_NAME` = 'idx_dating_invite_sent');

SET @sql = IF(@index_exists = 0,
  'ALTER TABLE `invite`
     ADD KEY `idx_dating_invite_sent` (`site_id`, `status`, `sent_at`)',
  'SELECT ''индекс уже есть — пропуск'' AS пропуск');

PREPARE st FROM @sql;
EXECUTE st;
DEALLOCATE PREPARE st;
