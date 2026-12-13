import { useLive } from '../lib/live';
import { ExternalLink } from 'lucide-react';
import type { RadioLink } from '../lib/types';
import type { RadioLinkGroup } from '../lib/types';
import { CopyButton } from './CopyButton';
import { EmptyState } from './States';

interface LinkListProps {
  links: RadioLink[];
  groups?: RadioLinkGroup[];
  emptyHint?: string;
}

function LinkRow({ link }: { link: RadioLink }) {
  return (
    <div className={`link-row ${link.primary ? 'link-row--primary' : ''}`.trim()}>
      <div className="link-row__text">
        <span className="link-row__label">{link.label}</span>
        {link.description && <span className="link-row__hint">{link.description}</span>}
      </div>
      <span className="link-row__url">{link.url}</span>
      <div className="link-row__actions">
        <CopyButton value={link.url} showLabel={link.primary} />
        <a
          className="icon-btn icon-btn--sm"
          href={link.url}
          target="_blank"
          rel="noreferrer noopener"
          aria-label={`Открыть ${link.label} в новой вкладке`}
          title="Открыть"
        >
          <ExternalLink size={14} aria-hidden="true" />
        </a>
      </div>
    </div>
  );
}

/** Блок ссылок на трансляцию — только данные серверного `links`. */
function GroupRows({ group, title }: { group: RadioLinkGroup; title?: string }) {
  return (
    <div className="link-group">
      {title && <h3 className="link-group__title">{title}</h3>}
      <div className="link-list">
        {group.links.map((link) => <LinkRow key={`${link.key}-${link.url}`} link={link} />)}
      </div>
    </div>
  );
}

export function LinkList({ links, groups, emptyHint = 'Сервер ещё не сформировал ссылки' }: LinkListProps) {
  const { playbackOrigin, reserveEntry } = useLive();
  const currentOrigin = playbackOrigin || reserveEntry;
  const activeIndex = groups?.findIndex((group) => group.origin.origin === currentOrigin) ?? -1;
  const primaryIndex = groups?.findIndex((group) => group.origin.primary) ?? -1;
  const selectedIndex = activeIndex >= 0 ? activeIndex : primaryIndex;
  const orderedGroups = groups && selectedIndex >= 0
    ? [groups[selectedIndex], ...groups.filter((_, index) => index !== selectedIndex)]
    : [];
  if (orderedGroups.length > 0) {
    const [selected, ...remaining] = orderedGroups;
    const primaryRemaining = remaining.filter((group) => group.origin.primary);
    const reserveRemaining = remaining.filter((group) => !group.origin.primary);
    return (
      <div className="link-groups">
        <section aria-label={selected.origin.primary ? 'Основной адрес' : 'Резервный адрес'}>
          <div className="link-group__role">{selected.origin.primary ? 'Основной адрес' : 'Резервный адрес'}</div>
          <div className="link-group__origin">{selected.origin.label}</div>
          <GroupRows group={selected} />
        </section>
        {primaryRemaining.length > 0 && (
          <details key="primary" className="link-groups__details">
            <summary>Основной адрес</summary>
            {primaryRemaining.map((group) => <GroupRows key={group.origin.origin} group={group} title={group.origin.label} />)}
          </details>
        )}
        {reserveRemaining.length > 0 && (
          <details key="reserves" className="link-groups__details">
            <summary>Резервные ссылки</summary>
            {reserveRemaining.map((group) => <GroupRows key={group.origin.origin} group={group} title={group.origin.label} />)}
          </details>
        )}
        {links.filter((link) => link.key === 'http_mp3').map((link) => <LinkRow key={link.url} link={link} />)}
      </div>
    );
  }
  if (links.length === 0) {
    return <EmptyState compact title="Ссылки недоступны" description={emptyHint} />;
  }
  return (
    <div className="link-list">
      {links.map((link) => <LinkRow key={`${link.key}-${link.url}`} link={link} />)}
    </div>
  );
}
