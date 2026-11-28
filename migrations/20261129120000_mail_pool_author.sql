-- Кто написал письмо — агент или человек: колонка `author` в четырёх пулах (2026-11-29)
--
-- ЗАЧЕМ. Владелец собирает ответы, написанные живыми людьми, чтобы строить
-- ответы агента похожими. В чатах автор различим давно (`message.by_agent`),
-- а у писем — нет: «Письмо руками» и ручной ответ из «Фавориты → Диалоги»
-- ложатся в те же пулы, что письма агента, и отличить их было нечем. Пустой
-- `message_id` признаком не служит: на проде он пуст у 839 из 1896 ушедших
-- писем «Приставания», а руками написана малая их часть.
--
-- ЧТО. `author` ENUM('agent', 'human'). Ставят его двери записи: ручные —
-- 'human', прочие получают умолчание 'agent'.
--
-- ⚠⚠ Два шага, как у `message.received_at`: сперва колонка **без умолчания**,
-- затем разметка накопленного по признакам, затем умолчание для новых строк.
--
-- РАЗМЕТКА ПРОШЛОГО (сверено с продом 29.11.2026):
-- * `favorite_mail`: ручная отправка («Письмо руками», кнопка под разговором)
--   появилась 24.11.2026 и писала строку **без** номера обмена у соседа; агент
--   с октября пишет с номером, а генерация писем избранным с тех дней выключена.
--   С 24.11 без номера — 520 строк при 63 разных текстах (один текст уходил
--   многим через «Выбрать всех»), с номером — 19. Значит: с 24.11 и без номера —
--   `human`. Строки без номера до 24.11 (13.09–10.10) — режим агента «один
--   шаблон на заход», когда номера ещё не было: `agent`.
-- * `mail_reply`: ручной ответ заведён 28.11.2026 и ещё не использовался; шесть
--   строк без номера — ответы агента сентября–октября: всё `agent`.
-- * `mailing`, `intention_mail`: пишет только агент — `agent`.

SELECT 'ДО' AS этап, COUNT(*) AS колонок FROM `information_schema`.`COLUMNS`
 WHERE `TABLE_SCHEMA` = DATABASE() AND `COLUMN_NAME` = 'author'
   AND `TABLE_NAME` IN ('mailing', 'favorite_mail', 'mail_reply', 'intention_mail');

SET @t = 'mailing';
SET @есть = (SELECT COUNT(*) FROM `information_schema`.`COLUMNS`
              WHERE `TABLE_SCHEMA` = DATABASE() AND `TABLE_NAME` = @t AND `COLUMN_NAME` = 'author');
SET @sql = IF(@есть = 0, 'ALTER TABLE `mailing` ADD COLUMN `author` ENUM(''agent'', ''human'') NULL COMMENT ''кто написал текст: agent | human''', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;
ALTER TABLE `mailing` ALTER COLUMN `author` SET DEFAULT 'agent';

SET @t = 'favorite_mail';
SET @есть = (SELECT COUNT(*) FROM `information_schema`.`COLUMNS`
              WHERE `TABLE_SCHEMA` = DATABASE() AND `TABLE_NAME` = @t AND `COLUMN_NAME` = 'author');
SET @sql = IF(@есть = 0, 'ALTER TABLE `favorite_mail` ADD COLUMN `author` ENUM(''agent'', ''human'') NULL COMMENT ''кто написал текст: agent | human''', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;
ALTER TABLE `favorite_mail` ALTER COLUMN `author` SET DEFAULT 'agent';

SET @t = 'mail_reply';
SET @есть = (SELECT COUNT(*) FROM `information_schema`.`COLUMNS`
              WHERE `TABLE_SCHEMA` = DATABASE() AND `TABLE_NAME` = @t AND `COLUMN_NAME` = 'author');
SET @sql = IF(@есть = 0, 'ALTER TABLE `mail_reply` ADD COLUMN `author` ENUM(''agent'', ''human'') NULL COMMENT ''кто написал текст: agent | human''', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;
ALTER TABLE `mail_reply` ALTER COLUMN `author` SET DEFAULT 'agent';

SET @t = 'intention_mail';
SET @есть = (SELECT COUNT(*) FROM `information_schema`.`COLUMNS`
              WHERE `TABLE_SCHEMA` = DATABASE() AND `TABLE_NAME` = @t AND `COLUMN_NAME` = 'author');
SET @sql = IF(@есть = 0, 'ALTER TABLE `intention_mail` ADD COLUMN `author` ENUM(''agent'', ''human'') NULL COMMENT ''кто написал текст: agent | human''', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;
ALTER TABLE `intention_mail` ALTER COLUMN `author` SET DEFAULT 'agent';

UPDATE `favorite_mail` SET `author` = 'human'
 WHERE `author` IS NULL AND `message_id` IS NULL AND `created_at` >= '2026-11-24 00:00:00';
UPDATE `favorite_mail`  SET `author` = 'agent' WHERE `author` IS NULL;
UPDATE `mail_reply`     SET `author` = 'agent' WHERE `author` IS NULL;
UPDATE `mailing`        SET `author` = 'agent' WHERE `author` IS NULL;
UPDATE `intention_mail` SET `author` = 'agent' WHERE `author` IS NULL;

SELECT 'ПОСЛЕ' AS этап, COUNT(*) AS колонок FROM `information_schema`.`COLUMNS`
 WHERE `TABLE_SCHEMA` = DATABASE() AND `COLUMN_NAME` = 'author'
   AND `TABLE_NAME` IN ('mailing', 'favorite_mail', 'mail_reply', 'intention_mail');

SELECT 'favorite_mail' AS пул, `author`, COUNT(*) AS писем FROM `favorite_mail` GROUP BY `author`;
