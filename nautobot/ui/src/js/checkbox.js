const ITEM_CHECKBOX_SELECTOR = 'input[type="checkbox"][name="pk"]';
const TOGGLE_CHECKBOX_SELECTOR = 'input[type="checkbox"].toggle';
const SELECT_ALL_BOX_SELECTOR = '#select_all_box';
const SELECT_ALL_CHECKBOX_SELECTOR = '#select_all';
const OBJECT_LIST_FORM_SELECTOR = '#object_list_form';

/**
 * Get row primary key checkboxes (`<input type="checkbox" name="pk">` elements) of currently selected rows.
 * @returns {HTMLInputElement[]} Array of currently selected row primary key checkboxes.
 */
const getSelectedPkCheckboxes = () => [
  ...(document
    .querySelector(OBJECT_LIST_FORM_SELECTOR)
    ?.querySelectorAll(`${ITEM_CHECKBOX_SELECTOR}:not(.visually-hidden):checked`) ?? []),
];

/**
 * Get primary keys of currently selected rows, serialized as JSON.
 * @returns {string} JSON-serialized array of currently selected row primary keys.
 */
export const getSelectedPks = () => JSON.stringify(getSelectedPkCheckboxes().map((checkbox) => checkbox.value));

/**
 * Check whether the `#select_all` checkbox is selected.
 * @returns {boolean} `true` when the `#select_all` checkbox is selected, `false` otherwise.
 */
export const areAllSelected = () => document.querySelector(SELECT_ALL_CHECKBOX_SELECTOR)?.checked ?? false;

/**
 * Set checkbox `checked` state while dispatching proper events. Do nothing if `checkbox.checked` state is already the
 * same as passed `checked` parameter.
 * @param {HTMLInputElement} checkbox - Checkbox HTML element.
 * @param {boolean} checked - `checked` state to be set.
 * @returns {void} Do not return any value, set given HTML element state and dispatch `'change'` and `'input'` events.
 */
const setChecked = (checkbox, checked) => {
  if (checkbox.checked !== checked) {
    checkbox.checked = checked;
    // Defer dispatching events with `setTimeout` to prevent handling intermediate states during sequential updates.
    setTimeout(() => {
      checkbox.dispatchEvent(new Event('change', { bubbles: true, cancelable: true }));
      checkbox.dispatchEvent(new Event('input', { bubbles: true, cancelable: true }));
    });
  }
};

/**
 * Initialize custom logic handlers for `class="toggle ..."`, `name="pk"` and `#select_all` checkboxes.
 * @returns {void} Do not return any value, just initialize proper custom logic handlers for specific checkboxes.
 */
export const initializeCheckboxes = () => {
  // Track the last selected checkbox index for range selection.
  let lastSelectedIndex = null;

  /*
   * `onClick` and `onInput` event handlers both act on the same checkbox elements, but in slightly different scenarios:
   *   1. `onClick` is specifically tied to manual user interaction and is called only when user directly interacts with
   *      checkbox element. It handles:
   *        1.1. Checking/unchecking all individual checkboxes in the table when "toggle" checkbox is clicked.
   *        1.2. Shift-click range selection for individual checkboxes in the table.
   *   2. `onInput` is called after checkbox state is changed, regardless of the change being triggered programmatically
   *       or by manual user interaction. It handles:
   *         2.1. Showing/hiding "select all" box when "toggle" checkbox is checked/unchecked.
   *         2.2. Checking/unchecking "toggle" checkbox based on the collective state of individual checkboxes.
   *         2.3. Enabling/disabling buttons in "select all" box based on its checkbox state.
   */
  const onClick = (event) => {
    // "Toggle" checkbox for object lists (PK column). Notice distinction between handling `'click'` and `'input'` events.
    const toggleCheckbox = event.target.closest(TOGGLE_CHECKBOX_SELECTOR);
    if (toggleCheckbox) {
      const isChecked = toggleCheckbox.checked;

      // Check/uncheck all PK column checkboxes in the table.
      toggleCheckbox
        .closest('table')
        .querySelectorAll(`${ITEM_CHECKBOX_SELECTOR}:not(.visually-hidden)`)
        .forEach((checkbox) => setChecked(checkbox, isChecked));

      // Clicking the toggle directly makes the selection all-or-nothing, so it is no longer a partial selection.
      toggleCheckbox.indeterminate = false;

      // Reset last selected index when using toggle all
      lastSelectedIndex = null;
    }

    // Individual row item checkbox in object lists (PK column). Notice distinction between handling `'click'` and `'input'` events.
    const itemCheckbox = event.target.closest(ITEM_CHECKBOX_SELECTOR);
    if (itemCheckbox) {
      const table = itemCheckbox.closest('table');
      const allCheckboxes = [...table.querySelectorAll(`${ITEM_CHECKBOX_SELECTOR}:not(.visually-hidden)`)];
      const currentIndex = allCheckboxes.indexOf(itemCheckbox);

      // Handle shift-click for range selection/deselection in PK column.
      if (event.shiftKey && lastSelectedIndex !== null) {
        // Create range from previous click to current click
        const startIndex = Math.min(lastSelectedIndex, currentIndex);
        const endIndex = Math.max(lastSelectedIndex, currentIndex);

        // Use the clicked item's new state for entire range
        const shouldSelect = itemCheckbox.checked;

        // Apply to entire range
        allCheckboxes.slice(startIndex, endIndex + 1).forEach((checkbox) => setChecked(checkbox, shouldSelect));
      }

      // Always update anchor to current click (normal click or shift+click)
      lastSelectedIndex = currentIndex;
    }
  };

  const onInput = (event) => {
    // "Toggle" checkbox for object lists (PK column). Notice distinction between handling `'click'` and `'input'` events.
    const toggleCheckbox = event.target.closest(TOGGLE_CHECKBOX_SELECTOR);
    if (toggleCheckbox) {
      const isChecked = toggleCheckbox.checked;

      /*
       * Show/hide the select all objects form that contains the bulk action buttons.
       *
       * This deliberately uses `d-none` (`display: none`) rather than `visually-hidden`. The latter hides content
       * visually *while keeping it in the accessibility tree* - that is its entire purpose - so using it here left the
       * "select all matching query" checkbox and the bulk action buttons permanently reachable by Tab and announced by
       * screen readers on every list view, even with no rows selected (WCAG 1.3.2, 2.4.3).
       */
      const selectAllBox = document.querySelector(SELECT_ALL_BOX_SELECTOR);
      selectAllBox?.classList.toggle('d-none', !isChecked);

      if (selectAllBox && !isChecked) {
        const selectAll = document.querySelector(SELECT_ALL_CHECKBOX_SELECTOR);
        if (selectAll) {
          setChecked(selectAll, false);
        }
      }
    }

    // Individual row item checkbox in object lists (PK column). Notice distinction between handling `'click'` and `'input'` events.
    const itemCheckbox = event.target.closest(ITEM_CHECKBOX_SELECTOR);
    if (itemCheckbox) {
      const table = itemCheckbox.closest('table');
      const allCheckboxes = [...table.querySelectorAll(`${ITEM_CHECKBOX_SELECTOR}:not(.visually-hidden)`)];

      // Check or uncheck the "toggle" checkbox if all items are checked or any item is unchecked, respectively.
      const tableToggleCheckbox = table.querySelector(TOGGLE_CHECKBOX_SELECTOR);
      if (tableToggleCheckbox) {
        const hasUnchecked = allCheckboxes.some((checkbox) => !checkbox.checked);
        const hasChecked = allCheckboxes.some((checkbox) => checkbox.checked);
        setChecked(tableToggleCheckbox, !hasUnchecked);
        /*
         * Reflect a partial selection as the checkbox's indeterminate state. Without this, selecting some but not all
         * rows leaves the header checkbox looking and reporting itself as simply unchecked, which misrepresents the
         * selection to everyone and is all a screen reader user has to go on.
         */
        tableToggleCheckbox.indeterminate = hasChecked && hasUnchecked;
      }
    }

    // `selectAll` is the checkbox that selects all objects.
    const selectAll = event.target.closest(SELECT_ALL_CHECKBOX_SELECTOR);
    // `selectAllBox` is the form bulk action buttons container.
    const selectAllBox = event.target.closest(SELECT_ALL_BOX_SELECTOR);
    if (selectAll && selectAllBox) {
      // If the `selectAll` checkbox is checked, enable all form bulk action buttons.
      const isChecked = selectAll.checked;
      selectAllBox.querySelectorAll('button:not([data-nb-keep-disabled])').forEach((button) => {
        button.disabled = !isChecked;
      });
    }
  };

  document.addEventListener('click', onClick);
  document.addEventListener('input', onInput);
};
