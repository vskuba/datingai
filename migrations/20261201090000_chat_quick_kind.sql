-- Вид строки быстрого ответа: приветствие или продолжение разговора (2026-12-01)
--
-- ЗАЧЕМ. Быстрый ответ больше не случайный шаблон: агент выбирает из ~10
-- кандидатов пула строку под переписку (`chat_quick_pick.py`). Кандидаты берутся
-- **нужного вида**: его реплика после 15 минут тишины — начало разговора, и
-- уместно приветствие; иначе — нейтральная поддержка разговора. «hi there»
-- посреди разговора и «mm, give me a sec» первой репликой одинаково выдают шаблон.
--
-- ЧТО. Столбец `kind`: `start` | `continue`. Накопленные строки — `continue`:
-- прежние шаблоны («one sec, I'm with you») — все про паузу в разговоре.

SET @kind_exists = (SELECT COUNT(*) FROM `information_schema`.`COLUMNS`
                     WHERE `TABLE_SCHEMA` = DATABASE()
                       AND `TABLE_NAME` = 'chat_quick'
                       AND `COLUMN_NAME` = 'kind');

SET @sql = IF(@kind_exists = 0,
  'ALTER TABLE `chat_quick`
     ADD COLUMN `kind` ENUM(''start'', ''continue'') NOT NULL DEFAULT ''continue''
       COMMENT ''start — приветствие, continue — продолжение разговора'' AFTER `body`,
     ADD KEY `idx_chat_quick_site_kind` (`site_id`, `kind`)',
  'SELECT ''столбец уже есть — пропуск'' AS skip');

PREPARE st FROM @sql;
EXECUTE st;
DEALLOCATE PREPARE st;
