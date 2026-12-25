-- Сайтын шинэ хүсэлт, Daywell захиалгын мэдэгдлийн хүлээн авагчид удирдлагыг (level >= 100) нэмнэ.
-- Яагаад: туршилтын MC-0004-ийн мэдэгдэл CEO-гийн утсанд ирээгүй (2026-12-24).
-- Одоогийн хүлээн авагчийг ХАСАХГҮЙ, зөвхөн нэмнэ. Утас кодод бичигдэхгүй (репо нийтийн). Идемпотент.
insert into public.app_config (key, value, updated_at)
select 'maestro_notify', jsonb_build_object('to', jsonb_agg(p order by p)), now()
from (
  select regexp_replace(e.phone, '\D', '', 'g') p from public.employees e
  where e.merged_into is null and coalesce(e.status, '') <> 'гарсан' and e.level >= 100
    and length(regexp_replace(coalesce(e.phone, ''), '\D', '', 'g')) >= 6
  union
  select regexp_replace(v, '\D', '', 'g') from public.app_config c,
    jsonb_array_elements_text(case when jsonb_typeof(c.value->'to') = 'array' then c.value->'to' else '[]'::jsonb end) v
  where c.key = case when exists (select 1 from public.app_config m where m.key = 'maestro_notify'
      and jsonb_typeof(m.value->'to') = 'array' and jsonb_array_length(m.value->'to') > 0) then 'maestro_notify' else 'pbx_notify' end
    and length(regexp_replace(v, '\D', '', 'g')) >= 6
) x
having count(*) > 0
on conflict (key) do update set value = public.app_config.value || excluded.value, updated_at = now();
