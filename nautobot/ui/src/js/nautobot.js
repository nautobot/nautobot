/* eslint import/order: ['error', { alphabetize: { order: 'asc' }, 'newlines-between': 'ignore' }] */

import * as bootstrap from 'bootstrap';
window.bootstrap = bootstrap;

import ClipboardJS from 'clipboard';
window.ClipboardJS = ClipboardJS;

import * as echarts from 'echarts';
window.echarts = echarts;

import flatpickr from 'flatpickr';
window.flatpickr = flatpickr;

import hljs from 'highlight.js/lib/core';
import graphql from 'highlight.js/lib/languages/graphql';
import json from 'highlight.js/lib/languages/json';
import xml from 'highlight.js/lib/languages/xml';
import yaml from 'highlight.js/lib/languages/yaml';

import htmx from 'htmx.org';
window.htmx = htmx;

import 'htmx-ext-json-enc';

hljs.registerLanguage('graphql', graphql);
hljs.registerLanguage('json', json);
hljs.registerLanguage('xml', xml);
hljs.registerLanguage('yaml', yaml);
window.hljs = hljs;

import jQuery from 'jquery';
window.jQuery = jQuery;
window.$ = window.jQuery;

import 'jquery-ui';
import 'jquery-ui/ui/widgets/sortable.js';

import get from 'lodash.get';
window._ = { get }; // eslint-disable-line id-length

import 'select2';

import { areAllSelected, getSelectedPks, initializeCheckboxes } from './checkbox.js';
import { initializeClipboard } from './clipboard.js';
import { initializeCollapseToggleAll } from './collapse.js';
import { initializeConditionsEditor, nextIndex } from './conditions-editor.js';
import { initializeDraggable } from './draggable.js';
import { initializeDrawers } from './drawer.js';
import { getEchartsOptionsThemeOverrides } from './echarts.js';
import { initializeExportFields } from './export-fields.js';
import { getFavoriteLink, getFavoriteName, initializeFavorites } from './favorites.js';
import { getFieldAutoId, initializeFormEvents, initializeRequiredMessages, observeFormStickyFooters } from './form.js';
import { loadState, pushState, replaceState, saveState } from './history.js';
import { initializeHtmxButtonSpinner } from './htmx-button-spinner.js';
import { initializeToasts, refreshMessages, watchMessages } from './messages.js';
import { initializeModal } from './modal.js';
import { initializeOverviews } from './overview.js';
import { initializeSearch } from './search.js';
import { initializeSelect2Fields, setSelect2Value } from './select2.js';
import { initializeSidenav } from './sidenav.js';
import { observeCollapseTabs } from './tabs.js';
import { initializeTheme } from './theme.js';
import { initializeSubtrees } from './tree.js';
import { createElement } from './utils.js';

window.nb ??= {};

// Export `getFieldAutoId` before `'DOMContentLoaded'` for convenience, because existing apps forms may need to use it.
window.nb.form = { getFieldAutoId };

// Export `createElement` so inline template scripts can build DOM nodes from user-controlled text without `innerHTML`.
window.nb.utils = { createElement };

document.addEventListener('DOMContentLoaded', () => {
  // History
  loadState();
  window.nb.history = { pushState, replaceState, saveState };

  // Tooltips
  // https://getbootstrap.com/docs/5.3/components/tooltips/#enable-tooltips
  [...document.querySelectorAll('[data-bs-toggle="tooltip"]')].forEach((tooltip) => new bootstrap.Tooltip(tooltip));

  // Sidenav
  initializeSidenav();

  // Checkbox
  window.nb.checkbox = { areAllSelected, getSelectedPks, initializeCheckboxes };

  // Clipboard (copy-to-clipboard buttons)
  initializeClipboard();

  // Collapse
  initializeCollapseToggleAll();

  // Conditions editor
  initializeConditionsEditor();
  window.nb.conditions = { nextIndex };

  // Draggable
  initializeDraggable();

  // Drawer
  initializeDrawers();

  // Export field picker
  initializeExportFields();

  // ECharts
  window.nb.echarts = { getEchartsOptionsThemeOverrides };

  // Favorites
  window.nb.favorites = { getFavoriteLink, getFavoriteName, initializeFavorites };

  // Form
  // TODO(norbert-mieczkowski-codilime): for htmx SPA-like behavior, re-initialize sticky footers like tabs below.
  observeFormStickyFooters();
  initializeRequiredMessages();

  // HTMX button spinner
  initializeHtmxButtonSpinner();

  // Messages
  initializeToasts();
  window.nb.messages = { initializeToasts, refreshMessages, watchMessages };

  // Modal
  initializeModal();

  // Overview
  initializeOverviews();

  // Search
  initializeSearch();

  // Select2
  window.nb.select2 = { initializeSelect2Fields, setSelect2Value };

  // Tabs
  /*
   * TODO(norbert-mieczkowski-codilime): listen for proper event type(s) to re-initialize collapse tabs observers when
   *   htmx dynamic content reloading is implemented. Said re-initialization should be as simple as something like:
   *   ```js
   *   let unobserveCollapseTabs = observeCollapseTabs();
   *   document.body.addEventListener('htmx:xhr:loadend', () => unobserveCollapseTabs());
   *   document.body.addEventListener('htmx:load', () => {
   *     unobserveCollapseTabs = observeCollapseTabs();
   *   });
   *   ```
   */
  observeCollapseTabs();

  // Trees
  initializeSubtrees();

  // Theme
  initializeTheme();

  // Remove the blur after clicking the footer links that are opening mostly in the new tab
  // Keeping focus on those items is what keeps the tooltip as well
  document.querySelectorAll('a[data-bs-toggle="tooltip"], div[data-bs-toggle="tooltip"] > a').forEach((el) => {
    el.addEventListener('click', () => {
      el.blur();
    });
  });

  // When modal is being closed, bootstrap automatically restore the focus on the element that was triggering the modal
  // As a result, after modal close tooltip was triggered as well
  document.addEventListener('hidden.bs.modal', () => {
    document.querySelectorAll('[data-bs-toggle="tooltip"] > a, [data-bs-toggle="tooltip"] > button').forEach((el) => {
      el.blur();
    });
  });

  // Hide any shown tooltip when a modal opens (e.g. from the embedded-action "+" / search buttons).
  // Bootstrap never receives the `mouseleave` that would hide it, because the modal covers the trigger element first.
  document.addEventListener('show.bs.modal', () => {
    document.querySelectorAll('[data-bs-toggle="tooltip"]').forEach((el) => {
      bootstrap.Tooltip.getInstance(el)?.hide();
    });
  });
});

/*
 * Nautobot form events UI API is a special case which has its own `'DOMContentLoaded'` listener, and needs to be
 * **registered after**, but **initialized before** the main `'DOMContentLoaded'` listener above is fired, hence this
 * seemingly strange specific place of the actual function call.
 */
initializeFormEvents();
