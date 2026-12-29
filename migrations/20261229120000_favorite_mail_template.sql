-- Библиотека шаблонов писем избранным (2026-12-29)
--
-- ЗАЧЕМ. Агент, сочинявший письмо избранному с нуля, писал длинно и одинаково:
-- вход почти один и тот же — и выход тоже. Решение владельца 29.12.2026: агент
-- не придумывает письмо, а **переделывает** случайное письмо живого оператора.
-- Для этого письма оператора нужны библиотекой, а не строками пула.
--
-- ЧТО. `favorite_mail_template` — тексты сайта, и `favorite_mail.template_id` —
-- из какого шаблона сделано письмо. По нему один шаблон не уходит мужчине
-- дважды, от какой бы анкеты ни писали, и по нему же считаются ответы.
--
-- ⚠⚠ САМИХ ПИСЕМ ЗДЕСЬ НЕТ, и это намеренно: репозиторий публичный, а письма —
-- переписка с живыми людьми. Наполняется таблица прямо в базе.
--
-- ⚠ Не путать с `mail`: там шаблоны **рассылки**, занятие другое, и общего
-- состояния у них нет (решение владельца 29.11.2026).
--
-- ⚠ `template_id` без внешнего ключа и `NULL` у писем без шаблона: удалённый
-- шаблон не должен уносить историю отправленного.
--
-- Идемпотентность: таблица, колонка и индекс — по условию отсутствия.

SELECT 'ДО' AS этап,
       (SELECT COUNT(*) FROM `information_schema`.`TABLES`
         WHERE `TABLE_SCHEMA` = DATABASE() AND `TABLE_NAME` = 'favorite_mail_template') AS таблица_есть,
       (SELECT COUNT(*) FROM `information_schema`.`COLUMNS`
         WHERE `TABLE_SCHEMA` = DATABASE() AND `TABLE_NAME` = 'favorite_mail'
           AND `COLUMN_NAME` = 'template_id') AS колонка_есть;

CREATE TABLE IF NOT EXISTS `favorite_mail_template` (
    `id` INT NOT NULL AUTO_INCREMENT,
    `site_id` INT NOT NULL COMMENT 'сайт, чьим анкетам шаблон доступен',
    `body` TEXT NOT NULL COMMENT 'письмо оператора: основа для переделки, само не уходит',
    `season` VARCHAR(16) NOT NULL DEFAULT ''
        COMMENT 'когда уместно: christmas, new_year, winter, spring, summer, autumn, valentine; пусто — всегда',
    `is_on` TINYINT(1) NOT NULL DEFAULT 1 COMMENT 'снят — не берётся, но история по нему цела',
    `used_at` DATETIME NULL COMMENT 'когда брали последний раз',
    `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (`id`),
    INDEX `idx_favorite_mail_template_pick` (`site_id`, `is_on`, `season`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='Библиотека писем оператора: из них агент делает письма избранным';

SET @есть = (SELECT COUNT(*) FROM `information_schema`.`COLUMNS`
              WHERE `TABLE_SCHEMA` = DATABASE() AND `TABLE_NAME` = 'favorite_mail'
                AND `COLUMN_NAME` = 'template_id');
SET @sql = IF(@есть = 0, 'ALTER TABLE `favorite_mail` ADD COLUMN `template_id` INT NULL COMMENT ''шаблон favorite_mail_template, из которого сделано письмо''', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @есть = (SELECT COUNT(*) FROM `information_schema`.`STATISTICS`
              WHERE `TABLE_SCHEMA` = DATABASE() AND `TABLE_NAME` = 'favorite_mail'
                AND `INDEX_NAME` = 'idx_favorite_mail_template');
SET @sql = IF(@есть = 0, 'ALTER TABLE `favorite_mail` ADD INDEX `idx_favorite_mail_template` (`site_id`, `uid`, `template_id`)', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SELECT 'ПОСЛЕ' AS этап,
       (SELECT COUNT(*) FROM `information_schema`.`COLUMNS`
         WHERE `TABLE_SCHEMA` = DATABASE() AND `TABLE_NAME` = 'favorite_mail'
           AND `COLUMN_NAME` = 'template_id') AS колонка_есть;
