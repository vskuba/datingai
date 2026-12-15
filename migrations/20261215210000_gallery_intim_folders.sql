-- Интимные папки галереи — своей настройкой сайта (2026-12-15)
--
-- ЗАЧЕМ. Владелец разделил папки галереи: `gallery_folders` теперь только
-- **публичные** (их снимки уходят людям — рассылка, подарок, обещанное фото),
-- интимные — новой настройкой `gallery_intim_folders`; логика интимных будет своя.
--
-- На проде у двух сайтов (LadaDate, Step2Love) стояло `public,intim`. Переносим
-- `intim` в новую настройку. Обход от этого не меняется: он берёт обе
-- настройки вместе (`gallery_index_wanted_groups`), и набор папок остаётся тем же.
--
-- ⚠ Трогаем только точное значение `public,intim` и только там, где новой
-- настройки ещё нет: иные раскладки человек разнесёт сам на странице, а
-- угаданный разбор чужой строки мог бы увести публичную папку в интимные.
--
-- ⚠ `settings` — JSON-объект со строковыми значениями (так пишет страница
-- настроек и `JSON_SET` сюиты), отсюда строки, а не массивы.

UPDATE site
   SET settings = JSON_SET(settings,
                           '$.gallery_folders', 'public',
                           '$.gallery_intim_folders', 'intim')
 WHERE JSON_UNQUOTE(JSON_EXTRACT(settings, '$.gallery_folders')) = 'public,intim'
   AND JSON_EXTRACT(settings, '$.gallery_intim_folders') IS NULL;
