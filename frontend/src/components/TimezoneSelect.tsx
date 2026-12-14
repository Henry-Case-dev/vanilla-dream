import { useId, useMemo, useState } from 'react';
import { Search } from 'lucide-react';
import { timeZoneOptions } from '../lib/format';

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

/** Поисковый select часового пояса: первый пункт — наследование default. */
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
  const generated = useId();
  const fieldId = id ?? generated;
  const [query, setQuery] = useState('');
  const zones = useMemo(() => timeZoneOptions(), []);
  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return zones;
    return zones.filter((zone) => zone.toLowerCase().includes(needle));
  }, [zones, query]);
  const selectedValue = value === null ? DEFAULT_SENTINEL : value;
  const optionZones = useMemo(() => {
    if (selectedValue === DEFAULT_SENTINEL || filtered.includes(selectedValue)) return filtered;
    return [selectedValue, ...filtered];
  }, [filtered, selectedValue]);
  const selectOptions = allowDefault
    ? optionZones
    : optionZones;

  return (
    <div className={`field ${error ? 'field--error' : ''}`.trim()}>
      <label className="field__label" htmlFor={fieldId}>
        {label}
      </label>
      <div className="tz-select">
        <div className="tz-select__search">
          <Search size={14} aria-hidden="true" />
          <input
            type="search"
            value={query}
            placeholder="Поиск часового пояса"
            aria-label={`Поиск: ${label}`}
            disabled={disabled}
            onChange={(event) => setQuery(event.target.value)}
          />
        </div>
        <select
          id={fieldId}
          className={`select ${error ? 'input--error' : ''}`.trim()}
          value={selectedValue}
          disabled={disabled}
          onChange={(event) => {
            const next = event.target.value;
            onChange(next === DEFAULT_SENTINEL ? null : next);
          }}
        >
          {allowDefault && (
            <option value={DEFAULT_SENTINEL}>
              {defaultLabel ? `По умолчанию — ${defaultLabel}` : 'По умолчанию'}
            </option>
          )}
          {selectOptions.map((zone) => (
            <option key={zone} value={zone}>
              {zone}
            </option>
          ))}
          {!allowDefault && selectedValue !== DEFAULT_SENTINEL && !selectOptions.includes(selectedValue) && (
            <option value={selectedValue}>{selectedValue}</option>
          )}
        </select>
      </div>
      {error ? (
        <span className="field__error" role="alert">
          {error}
        </span>
      ) : hint ? (
        <span className="field__hint">{hint}</span>
      ) : null}
    </div>
  );
}
