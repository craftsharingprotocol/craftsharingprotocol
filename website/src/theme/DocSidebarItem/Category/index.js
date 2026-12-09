import React from 'react';
import Category from '@theme-original/DocSidebarItem/Category';

export default function SectionCategory(props) {
  function keepSectionOpen(event) {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
    const link = event.currentTarget;
    const expanded = link.nextElementSibling?.getAttribute('aria-expanded') === 'true';
    if (expanded && link.getAttribute('aria-current') === 'page') {
      event.preventDefault();
      event.stopPropagation();
    }
  }

  return <Category {...props} onClickCapture={keepSectionOpen} />;
}
