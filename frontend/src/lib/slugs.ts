const TRANSLITERATION: Record<string, string> = {
  а: 'a', б: 'b', в: 'v', г: 'g', д: 'd', е: 'e', ё: 'e', ж: 'zh', з: 'z',
  и: 'i', й: 'y', к: 'k', л: 'l', м: 'm', н: 'n', о: 'o', п: 'p', р: 'r',
  с: 's', т: 't', у: 'u', ф: 'f', х: 'h', ц: 'ts', ч: 'ch', ш: 'sh', щ: 'sch',
  ъ: '', ы: 'y', ь: '', э: 'e', ю: 'yu', я: 'ya',
};

export const SLUG_PATTERN = /^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?$/;

export const RESERVED_SLUGS = new Set([
  'api', 'admin', 'auth', 'invite', 'reset', 'password-reset', 'assets', 'static',
  'platform', 'login', 'logout', 'health', 'public', 'internal', 'backups',
  'backup', 'favicon', 'manifest', 'robots', 'index', 'sitemap', 'stations',
  'station', 'settings', 'services', 'resources',
]);

export function validateSlug(raw: string): string | null {
  const slug = raw.trim();
  if (!slug) return 'Укажите адрес станции';
  if (!SLUG_PATTERN.test(slug)) {
    return 'Только латиница в нижнем регистре, цифры и дефис; без дефиса в начале и конце';
  }
  if (RESERVED_SLUGS.has(slug)) return 'Этот адрес зарезервирован';
  return null;
}

export function slugifyName(name: string): string {
  const latin = Array.from(name.trim().toLowerCase())
    .map((char) => TRANSLITERATION[char] ?? char)
    .join('');
  const slug = latin
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 32)
    .replace(/-+$/g, '');
  return slug;
}

/** Свободный по локальному списку и валидный slug; суффикс — при совпадении. */
export function suggestSlug(name: string, existing: Iterable<string> = []): string {
  const taken = new Set(Array.from(existing, (value) => value.toLowerCase()));
  const baseRaw = slugifyName(name) || 'station';
  let base = baseRaw.slice(0, 32).replace(/-+$/g, '') || 'radio';
  if (RESERVED_SLUGS.has(base)) base = `${base}-radio`.slice(0, 32);
  if (!taken.has(base) && !RESERVED_SLUGS.has(base)) return base;
  for (let suffix = 2; suffix < 1000; suffix += 1) {
    const tail = `-${suffix}`;
    const candidate = `${base.slice(0, 32 - tail.length).replace(/-+$/g, '')}${tail}`;
    if (!taken.has(candidate) && !RESERVED_SLUGS.has(candidate)) return candidate;
  }
  return base;
}
