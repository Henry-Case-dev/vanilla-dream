import { describe, expect, it } from 'vitest';
import {
  SEARCHABLE_SELECT_THRESHOLD,
  buildSearchIndex,
  clampSearchableActiveIndex,
  filterSearchOptions,
  isSearchableSelectEnabled,
  matchesSearchQuery,
} from '../../src/components/SearchableSelect';
import { buildTimezoneOptions } from '../../src/components/TimezoneSelect';
import { timeZoneOptions } from '../../src/lib/format';

describe('searchable select filtering', () => {
  const options = [
    { value: 'UTC', label: 'UTC' },
    { value: 'Asia/Tokyo', label: 'Asia/Tokyo', aliases: ['Tokyo', 'Токио'] },
    { value: 'Europe/Moscow', label: 'Europe/Moscow', aliases: ['Moscow', 'Москва'] },
    { value: 'America/New_York', label: 'America/New_York' },
    { value: 'disabled-zone', label: 'Disabled Zone', disabled: true },
  ];

  it('keeps the original order for an empty or whitespace query', () => {
    expect(filterSearchOptions(options, '')).toEqual(options);
    expect(filterSearchOptions(options, '   ')).toEqual(options);
    expect(filterSearchOptions(options, '')).toBe(options);
  });

  it('filters case-insensitively by label, value, aliases and Unicode tokens', () => {
    expect(filterSearchOptions(options, 'tokyo').map((item) => item.value)).toEqual([
      'Asia/Tokyo',
    ]);
    expect(filterSearchOptions(options, '  ASIA  tokyo ').map((item) => item.value)).toEqual([
      'Asia/Tokyo',
    ]);
    expect(filterSearchOptions(options, 'Asia/').map((item) => item.value)).toEqual([
      'Asia/Tokyo',
    ]);
    expect(filterSearchOptions(options, 'москва').map((item) => item.value)).toEqual([
      'Europe/Moscow',
    ]);
    expect(filterSearchOptions(options, 'ТОКИО').map((item) => item.value)).toEqual([
      'Asia/Tokyo',
    ]);
    expect(filterSearchOptions(options, 'ёж').length).toBe(0);
  });

  it('supports Cyrillic case folding and normalized Unicode input', () => {
    const cyrillic = [
      { value: 'moscow', label: 'Москва' },
      { value: 'yozh', label: 'Ёжик' },
      { value: 'yekb', label: 'Екатеринбург' },
    ];
    expect(filterSearchOptions(cyrillic, 'МОСК').map((item) => item.value)).toEqual(['moscow']);
    expect(filterSearchOptions(cyrillic, 'ёж').map((item) => item.value)).toEqual(['yozh']);
    expect(filterSearchOptions(cyrillic, 'екат').map((item) => item.value)).toEqual(['yekb']);
  });

  it('uses a prebuilt index without changing results and returns no invented option', () => {
    const index = buildSearchIndex(options);
    expect(filterSearchOptions(options, 'Moscow', index).map((item) => item.value)).toEqual([
      'Europe/Moscow',
    ]);
    expect(filterSearchOptions(options, 'нет-такого', index)).toEqual([]);
    expect(filterSearchOptions(options, 'disabled', index).map((item) => item.value)).toEqual([
      'disabled-zone',
    ]);
  });

  it('matches multi-token queries against compound labels', () => {
    expect(matchesSearchQuery(['Asia/Tokyo', 'Asia'], 'asia tokyo')).toBe(true);
    expect(matchesSearchQuery(['Asia/Tokyo'], 'asia moscow')).toBe(false);
    expect(matchesSearchQuery([], '')).toBe(true);
    expect(matchesSearchQuery([''], 'tokyo')).toBe(false);
  });

  it('clamps active index on dynamic option changes and skips disabled options', () => {
    const list = [
      { value: 'a', disabled: true },
      { value: 'b' },
      { value: 'c' },
      { value: 'd', disabled: true },
    ];
    expect(clampSearchableActiveIndex(list, 2)).toBe(2);
    expect(clampSearchableActiveIndex(list, 3)).toBe(2);
    expect(clampSearchableActiveIndex(list, 99)).toBe(2);
    expect(clampSearchableActiveIndex(list, 0)).toBe(1);
    expect(clampSearchableActiveIndex(list, 1, 'c')).toBe(2);
    expect(clampSearchableActiveIndex(list.slice(0, 2), 3)).toBe(1);
    expect(clampSearchableActiveIndex([], 0)).toBe(-1);
    expect(clampSearchableActiveIndex([{ value: 'x', disabled: true }], 0)).toBe(-1);
    expect(clampSearchableActiveIndex(list, -1)).toBe(-1);
    expect(clampSearchableActiveIndex(list, 0, 'disabled-missing')).toBe(1);
  });

  it('enables search at the agreed 15-option threshold or when forced', () => {
    expect(SEARCHABLE_SELECT_THRESHOLD).toBe(15);
    expect(isSearchableSelectEnabled(14)).toBe(false);
    expect(isSearchableSelectEnabled(15)).toBe(true);
    expect(isSearchableSelectEnabled(1, true)).toBe(true);
    expect(isSearchableSelectEnabled(30, false, 30)).toBe(true);
    expect(isSearchableSelectEnabled(29, false, 30)).toBe(false);
  });
});

describe('timezone options', () => {
  it('keeps canonical IANA values as labels and keeps the null sentinel option', () => {
    const zones = ['UTC', 'Asia/Tokyo', 'Europe/Moscow'];
    const options = buildTimezoneOptions(zones, null, true, 'Asia/Magadan');
    expect(options[0]).toEqual({
      value: '__default__',
      label: 'По умолчанию — Asia/Magadan',
      aliases: ['default', 'по умолчанию', 'Asia/Magadan'],
    });
    expect(options.slice(1).map((option) => [option.value, option.label])).toEqual([
      ['UTC', 'UTC'],
      ['Asia/Tokyo', 'Asia/Tokyo'],
      ['Europe/Moscow', 'Europe/Moscow'],
    ]);
  });

  it('keeps the current value accessible even when it is absent from the base list', () => {
    const options = buildTimezoneOptions(['UTC', 'Europe/Moscow'], 'Legacy/Zone', false);
    expect(options.map((option) => option.value)).toEqual(['Legacy/Zone', 'UTC', 'Europe/Moscow']);
    expect(options[0]?.label).toBe('Legacy/Zone');
  });

  it('uses Intl timezone list without artificial localized names', () => {
    const zones = timeZoneOptions();
    expect(zones.length).toBeGreaterThan(100);
    expect(zones).toContain('Asia/Tokyo');
    const options = buildTimezoneOptions(zones, 'Asia/Tokyo', false);
    expect(options.every((option) => option.label === option.value)).toBe(true);
    expect(filterSearchOptions(options, 'tokyo').map((option) => option.value)).toEqual([
      'Asia/Tokyo',
    ]);
    expect(filterSearchOptions(options, 'Asia/').length).toBeGreaterThan(1);
  });
});
