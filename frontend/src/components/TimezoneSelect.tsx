import { useMemo } from 'react';
import { timeZoneOptions } from '../lib/format';
import { SearchableSelect } from './SearchableSelect';
import type { SearchableOption } from './SearchableSelect';

const DEFAULT_SENTINEL = '__default__';

interface TimezoneSelectProps {
  label: string;
  value: string | null;
  onChange: (value: string | null) => void;
  defaultLabel?: string | null;
  allowDefault?: boolean;
  disabled?: boolean;
  hint?: string;
  error?: string | null;
  id?: string;
}

export function buildTimezoneOptions(
  zones: string[],
  value: string | null,
  allowDefault: boolean,
  defaultLabel?: string | null,
): SearchableOption[] {
  const options: SearchableOption[] = [];
  if (allowDefault) {
    options.push({
      value: DEFAULT_SENTINEL,
      label: defaultLabel ? `По умолчанию — ${defaultLabel}` : 'По умолчанию',
      aliases: ['default', 'по умолчанию', defaultLabel ?? ''],
    });
  }
  if (value !== null && value !== '' && !zones.includes(value)) {
    options.push({ value, label: value });
  }
  for (const zone of zones) {
    options.push({ value: zone, label: zone });
  }
  return options;
}

/** Поисковый combobox часового пояса: первый пункт — наследование default. */
export function TimezoneSelect({
  label,
  value,
  onChange,
  defaultLabel,
  allowDefault = true,
  disabled = false,
  hint,
  error,
  id,
}: TimezoneSelectProps) {
  const zones = useMemo(() => timeZoneOptions(), []);
  const options = useMemo(
    () => buildTimezoneOptions(zones, value, allowDefault, defaultLabel),
    [zones, value, allowDefault, defaultLabel],
  );
  const selectedValue = value === null ? (allowDefault ? DEFAULT_SENTINEL : '') : value;

  return (
    <SearchableSelect
      label={label}
      value={selectedValue}
      onChange={(next) => onChange(next === DEFAULT_SENTINEL ? null : next)}
      options={options}
      id={id}
      hint={hint}
      error={error}
      disabled={disabled}
      alwaysSearchable
      searchPlaceholder="Найти часовой пояс"
      searchLabel={`Поиск: ${label}`}
      placeholder={selectedValue || undefined}
    />
  );
}
