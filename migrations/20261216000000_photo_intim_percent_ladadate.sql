-- Интимное фото в чате LadaDate: 25% (2026-12-16)
--
-- ЗАЧЕМ. Владелец 15.12.2026: в чате LadaDate после каждых двух сообщений
-- собеседника с вероятностью 25% уходит платное фото из интимных папок
-- (`src/dating/photo_intim.py`). Доля — настройка сайта `photo_intim_percent`
-- на вкладке «Галерея», умолчание реестра — ноль (выключено), поэтому включаем
-- здесь только LadaDate.
--
-- ⚠ Отбор по адресу сайта, а не по номеру: `site_id` — номер закладки у соседа,
-- на другой установке за ним стоит другой сайт (как в
-- `20261012230000_site_presence_driver.sql`).
-- ⚠ Уже заданное значение не трогаем — человек мог выбрать своё.

UPDATE site
   SET settings = JSON_SET(COALESCE(settings, JSON_OBJECT()), '$.photo_intim_percent', '25')
 WHERE url LIKE '%ladadate.com%'
   AND JSON_EXTRACT(COALESCE(settings, JSON_OBJECT()), '$.photo_intim_percent') IS NULL;
