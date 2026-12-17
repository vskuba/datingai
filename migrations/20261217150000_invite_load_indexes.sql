-- Индексы `invite` под частый набор пула (2026-12-17)
--
-- ЗАЧЕМ. При темпе ~470 инвайтов в минуту и наборе пула раз в минуту сервер на
-- два ядра встал: набор спрашивает «кого уже звали» (`invite._invited`) —
-- `GROUP BY profile_id, uid` по **всем** инвайтам сайта с `MAX(sent_at)` и счётом
-- за сутки, — а подходящего индекса не было: `idx_dating_invite_site`
-- (`site_id, status, created_at`) отдаёт строки, но не группировку. Второй —
-- чистка по сроку (`invite_round._clean`: `site_id` и `created_at`), где
-- `status` в середине того же индекса не даёт идти по времени.
--
-- ⚠ Условно: повторный прогон и ручное заведение не роняют миграцию.
-- ⚠ `ADD INDEX` у InnoDB идёт без блокировки записи — отправка не встаёт.

-- ------------------------------------------- 1. «Кого уже звали»: пара и время
SET @sql := IF(
    (SELECT COUNT(*) FROM information_schema.STATISTICS
      WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'invite'
        AND INDEX_NAME = 'idx_dating_invite_pair_sent') = 0,
    'ALTER TABLE `invite`
       ADD INDEX `idx_dating_invite_pair_sent` (`site_id`, `profile_id`, `uid`, `status`, `sent_at`)',
    'SELECT ''idx_dating_invite_pair_sent уже на месте'' AS шаг');
PREPARE это FROM @sql; EXECUTE это; DEALLOCATE PREPARE это;

-- ------------------------------------------- 2. Чистка по сроку
SET @sql := IF(
    (SELECT COUNT(*) FROM information_schema.STATISTICS
      WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'invite'
        AND INDEX_NAME = 'idx_dating_invite_site_when') = 0,
    'ALTER TABLE `invite`
       ADD INDEX `idx_dating_invite_site_when` (`site_id`, `created_at`)',
    'SELECT ''idx_dating_invite_site_when уже на месте'' AS шаг');
PREPARE это FROM @sql; EXECUTE это; DEALLOCATE PREPARE это;
