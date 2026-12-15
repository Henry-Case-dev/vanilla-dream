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
  const { metadataOrigin, audioOrigin } = useLive();
  const isCurrent = (origin: string) => origin === metadataOrigin || origin === audioOrigin;
  const primaryGroup = groups?.find((group) => group.origin.primary) ?? null;
  const reserveGroups = groups?.filter((group) => !group.origin.primary) ?? [];
  if (groups && groups.length > 0) {
    return (
      <div className="link-groups">
        {primaryGroup && (
          <section
            aria-label="Основной адрес"
            data-origin-role="primary"
            data-current-connection={isCurrent(primaryGroup.origin.origin) ? 'true' : undefined}
          >
            <div className="link-group__role">Основной адрес</div>
            <div className="link-group__origin">{primaryGroup.origin.label}</div>
            <GroupRows group={primaryGroup} />
          </section>
        )}
        {reserveGroups.length > 0 && (
          <details className="link-groups__details">
            <summary>Резервные ссылки</summary>
            {reserveGroups.map((group) => (
              <section
                key={group.origin.origin}
                aria-label="Резервный адрес"
                data-origin-role="reserve"
                data-current-connection={isCurrent(group.origin.origin) ? 'true' : undefined}
              >
                <div className="link-group__reserve-role">Резервный адрес</div>
                <GroupRows group={group} title={group.origin.label} />
                {isCurrent(group.origin.origin) && (
                  <p className="link-group__connection">Текущее соединение</p>
                )}
              </section>
            ))}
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
