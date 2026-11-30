import React from 'react';

export interface TabOption<T extends string> {
  id: T;
  label: string;
  count?: number;
  icon?: React.ReactNode;
}

interface TabsProps<T extends string> {
  items: Array<TabOption<T>>;
  value: T;
  onChange: (value: T) => void;
  ariaLabel?: string;
}

export function Tabs<T extends string>({
  items,
  value,
  onChange,
  ariaLabel = 'Abas de navegação',
}: TabsProps<T>) {
  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      className="inline-flex flex-wrap items-center gap-1 p-1 rounded-md bg-[#0E1014] border border-[#252B37]"
    >
      {items.map((item) => {
        const active = item.id === value;
        return (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={active}
            onClick={() => onChange(item.id)}
            className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded text-xs font-medium transition-colors ${
              active
                ? 'bg-[#232833] text-[#EEF1F6] border border-[#343D4E]'
                : 'text-[#A8B2C3] border border-transparent hover:text-[#EEF1F6] hover:bg-[#16191F]'
            }`}
          >
            {item.icon}
            <span>{item.label}</span>
            {item.count !== undefined && (
              <span className="font-mono-tech text-[10px] text-[#707B8F]">{item.count}</span>
            )}
          </button>
        );
      })}
    </div>
  );
}
