import { useEffect, useRef, type ReactNode } from "react";

export type SettingsTab =
  | "chat"
  | "routing"
  | "cloud"
  | "models"
  | "privacy"
  | "analytics"
  | "account";

const tabs: { id: SettingsTab; label: string }[] = [
  { id: "chat", label: "Chat" },
  { id: "routing", label: "Routing" },
  { id: "cloud", label: "Cloud" },
  { id: "models", label: "Models" },
  { id: "privacy", label: "Privacy & storage" },
  { id: "analytics", label: "Analytics" },
  { id: "account", label: "Account" },
];

/** One settings page with a tab per area, replacing the single long scroll. */
export function SettingsPage({
  tab,
  onTab,
  onClose,
  panels,
}: {
  tab: SettingsTab;
  onTab: (tab: SettingsTab) => void;
  onClose: () => void;
  panels: Record<SettingsTab, ReactNode>;
}) {
  const body = useRef<HTMLDivElement>(null);
  useEffect(() => {
    body.current?.scrollTo?.({ top: 0 });
  }, [tab]);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <div className="modal-backdrop" onClick={onClose} role="presentation">
      <div
        className="modal settings-page"
        role="dialog"
        aria-modal="true"
        aria-labelledby="config-title"
        onClick={(event) => event.stopPropagation()}
      >
        <header className="modal-header">
          <h2 id="config-title">Settings</h2>
          <button
            className="quiet"
            onClick={onClose}
            aria-label="Close settings"
          >
            Close
          </button>
        </header>
        <div className="settings-layout">
          <nav
            className="settings-tabs"
            role="tablist"
            aria-label="Settings sections"
          >
            {tabs.map((item) => (
              <button
                key={item.id}
                role="tab"
                id={`tab-${item.id}`}
                aria-selected={tab === item.id}
                aria-controls="settings-panel"
                className={
                  tab === item.id ? "settings-tab active" : "settings-tab"
                }
                onClick={() => onTab(item.id)}
              >
                {item.label}
              </button>
            ))}
          </nav>
          <div
            className="settings-body"
            id="settings-panel"
            role="tabpanel"
            aria-labelledby={`tab-${tab}`}
            ref={body}
          >
            {panels[tab]}
          </div>
        </div>
      </div>
    </div>
  );
}
