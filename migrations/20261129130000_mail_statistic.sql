-- Статистика попыток писем: копим исходы, чтобы выйти на лимиты сайта (2026-11-29)
--
-- ЗАЧЕМ. Свои пределы сайт не объявляет — их можно установить только пробами и
-- ошибками (слова владельца 29.11.2026). Под 403 у Ladadate несколько разных
-- пределов: письма не-контактам за сутки (анкеты), его ящик за час и за сутки.
-- Замер по журналу запросов дал первую догадку — фаворит, писавший ей не дольше
-- двух недель назад, проходит и при выбранном пределе не-контактов (65 из 65), —
-- но журнал запросов живёт трое суток, выборка мала. Владелец: «сделай таблицу
-- mail statistic, будем вести там разные кейсы, чтобы потом точно выйти на
-- лимиты».
--
-- ЧТО. Строка на **каждую** попытку письма через API сайта, из любого пула:
-- исход разрешения (`ok` / `refused`), код отказа сайта (`ERROR_…`) и **когда он
-- последний раз писал ей** — на момент попытки (потом не восстановить: он может
-- написать завтра). Всё прочее — сколько она уже отправила за сутки, сколько
-- отказов его ящик собрал за час — считается из этой же таблицы по времени.
-- Отчёты — `src/dating/mail_statistic.py`.

CREATE TABLE IF NOT EXISTS `mail_statistic` (
  `id`          BIGINT       NOT NULL AUTO_INCREMENT,
  `site_id`     INT          NOT NULL,
  `profile_id`  INT          NOT NULL,
  `uid`         VARCHAR(32)  NOT NULL,
  `pool`        VARCHAR(20)  NOT NULL COMMENT 'mailing | favorite_mail | mail_reply | intention_mail',
  `outcome`     ENUM('ok', 'refused') NOT NULL,
  `reason`      VARCHAR(80)  NOT NULL DEFAULT '' COMMENT 'код отказа сайта (ERROR_…); пусто у ok',
  `his_last_at` DATETIME     NULL COMMENT 'его последнее сообщение ей на момент попытки; NULL — не писал',
  `tried_at`    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_mail_statistic_girl_day` (`site_id`, `profile_id`, `tried_at`),
  KEY `idx_mail_statistic_him` (`site_id`, `uid`, `tried_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='Попытки писем через API сайта: исход, код отказа, давность его последнего сообщения';

-- ⚠ Перенос того, что уже накоплено: журнал запросов (`request`) живёт трое
-- суток, и попытки последних дней иначе пропадут. Пул в журнале не записан:
-- пары из избранных метятся `favorite_mail`, прочие — `mailing`; давность — на
-- момент той попытки.
INSERT INTO `mail_statistic` (`site_id`, `profile_id`, `uid`, `pool`, `outcome`, `reason`,
                              `his_last_at`, `tried_at`)
SELECT r.`site_id`, r.`profile_id`, SUBSTRING_INDEX(r.`path`, '/', -1),
       IF(EXISTS (SELECT 1 FROM `favorite` f WHERE f.`profile_id` = r.`profile_id`
                    AND f.`uid` = SUBSTRING_INDEX(r.`path`, '/', -1)),
          'favorite_mail', 'mailing'),
       IF(r.`status` = 200, 'ok', 'refused'),
       IF(r.`status` = 200, '', COALESCE(REGEXP_SUBSTR(r.`error`, 'ERROR_[A-Z_]+'), '')),
       NULLIF(GREATEST(
         COALESCE((SELECT MAX(i.`date_post`) FROM `mail_in` i
                    WHERE i.`profile_id` = r.`profile_id`
                      AND i.`uid` = SUBSTRING_INDEX(r.`path`, '/', -1)
                      AND i.`date_post` <= r.`created_at`), '1970-01-01'),
         COALESCE((SELECT MAX(m.`created_at`) FROM `message` m
                    WHERE m.`profile_id` = r.`profile_id`
                      AND m.`sender_uid` = SUBSTRING_INDEX(r.`path`, '/', -1)
                      AND m.`direction` = 'in' AND m.`created_at` <= r.`created_at`),
                  '1970-01-01')), '1970-01-01'),
       r.`created_at`
  FROM `request` r
 WHERE r.`path` LIKE '/messages/check-send/%'
   AND r.`profile_id` IS NOT NULL
 ORDER BY r.`created_at`, r.`id`;

SELECT `pool`, `outcome`, COUNT(*) AS попыток FROM `mail_statistic` GROUP BY `pool`, `outcome`;
