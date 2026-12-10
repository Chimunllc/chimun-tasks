-- ═══ ХАТУУ УСТГАЛ = ЗӨВХӨН 5 ХҮСНЭГТЭД (2026-12-10, CEO: «үндсэн DB дээрээс дата устгахыг хязгаарла») ═══
-- Апп DELETE дууддаг ганц 5 хүснэгт: products, member_perms, role_perms, company_docs, product_aliases.
-- Бусад БҮХ хүснэгт, харагдацаас нэвтэрсэн ажилтан (authenticated) ба нийтийн (anon) устгах эрхийг хураана.
--
-- ⛔ ХАРАГДАЦЫГ ОРХИЖ БОЛОХГҮЙ: шинэчлэгдэх (auto-updatable) харагдацаар DELETE хийвэл үндсэн хүснэгтийн мөр
--    харагдацын эзний эрхээр (RLS-гүй) устна. 2026-12-10-нд v_salary_fin (цалингийн гүйлгээ), v_att_leaves_team
--    (чөлөө), app_config_public (тариф), rh_v_documents, rh_v_order_items ингэж нээлттэй байсныг олсон.
-- ⛔ ЭЗНИЙ DEFAULT PRIVILEGES: chimun-ийн үүсгэсэн шинэ хүснэгт бүр authenticated-д arwd (устгах ч) автоматаар
--    авдаг байв. Доорх мөр шинэ хүснэгтийг устгах эрхгүй төрүүлнэ; үнэхээр хэрэгтэй бол тэр хүснэгтэд ил grant бич.
-- Идемпотент — дахин ажиллуулж болно. db/rls.sql-ийн 9-р хэсэгтэй ИЖИЛ (тэр файлыг бүтнээр ажиллуулахгүйгээр).
-- Нэг хүснэгтэд устгах эрх үнэхээр хэрэгтэй бол тэр хүснэгтийн файлд ил grant бичиж, доорх жагсаалтад нэм.

begin;

do $$
declare t record;
begin
  for t in
    select c.relname
      from pg_class c join pg_namespace n on n.oid = c.relnamespace
     where n.nspname = 'public' and c.relkind in ('r', 'v', 'm', 'p', 'f')
       and c.relname not in ('products', 'member_perms', 'role_perms',
                             'company_docs', 'product_aliases')
  loop
    execute format('revoke delete, truncate on public.%I from authenticated, anon', t.relname);
  end loop;
end $$;

alter default privileges for role chimun in schema public revoke delete, truncate on tables from authenticated, anon;

commit;

notify pgrst, 'reload schema';
