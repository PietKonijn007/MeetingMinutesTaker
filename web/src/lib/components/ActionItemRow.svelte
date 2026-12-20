<script>
  import { formatDue, isOverdue } from '$lib/actions.js';
  import { api } from '$lib/api.js';
  import { goto } from '$app/navigation';
  import PersonAvatar from './PersonAvatar.svelte';

  /**
   * One confirmed or rejected action, on one line. Proposals are in ReviewList.
   * With `showMeeting` the owner, due date and meeting are in columns; inside a
   * meeting there is only the due date and the owner's initials. When there is
   * little room, they go under the text.
   *
   * With the row focused, Space checks it off, E edits and Enter opens the meeting.
   *
   * @type {{
   *   item: {
   *     id?: string,
   *     action_item_id?: string,
   *     description: string,
   *     owner: string | null,
   *     due_date: string | null,
   *     status: string,
   *     proposal_state?: string,
   *     meeting_id: string,
   *     meeting_title?: string
   *   },
   *   showMeeting?: boolean,
   *   onUpdate?: (item: any) => void
   * }}
   */
  let { item, showMeeting = true, onUpdate } = $props();

  let loading = $state(false);
  let editing = $state(false);
  let draft = $state({ description: '', owner: '', due_date: '' });

  const itemId = $derived(item.action_item_id || item.id);
  const proposalState = $derived(item.proposal_state || 'confirmed');
  const isRejected = $derived(proposalState === 'rejected');
  const isDone = $derived(item.status === 'done');
  const overdue = $derived(isOverdue(item) && !isRejected);

  async function patch(payload, optimistic) {
    if (!itemId) {
      console.error('Action item missing ID, cannot update:', item);
      return;
    }
    loading = true;
    try {
      const updated = await api.updateActionItem(itemId, payload);
      Object.assign(item, optimistic ?? updated);
      onUpdate?.(item);
    } catch (e) {
      console.error('Failed to update action item:', e);
    } finally {
      loading = false;
    }
  }

  async function toggleStatus() {
    const newStatus = isDone ? 'open' : 'done';
    await patch({ status: newStatus }, { status: newStatus });
  }

  async function accept() {
    await patch({ proposal_state: 'confirmed' }, { proposal_state: 'confirmed' });
  }

  function startEdit() {
    draft = {
      description: item.description || '',
      owner: item.owner || '',
      due_date: item.due_date || '',
    };
    editing = true;
  }

  async function saveEdit() {
    const payload = {
      description: draft.description.trim(),
      owner: draft.owner.trim(),
      due_date: draft.due_date.trim(),
    };
    if (!payload.description) {
      return;
    }
    await patch(payload, payload);
    editing = false;
  }

  function cancelEdit() {
    editing = false;
  }

  /** After checking it off, the row moves to Completed: go on with the row now in its place. */
  async function toggleAndMoveOn(row) {
    const at = [...document.querySelectorAll('[data-action-row]')].indexOf(row);
    await toggleStatus();
    for (let waited = 0; waited < 3000 && row.isConnected; waited += 100) {
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
    if (!row.isConnected && document.activeElement === document.body) {
      /** @type {HTMLElement} */ (document.querySelectorAll('[data-action-row]')[at])?.focus();
    }
  }

  function handleKeydown(e) {
    if (e.target !== e.currentTarget || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === ' ' && !isRejected) toggleAndMoveOn(e.currentTarget);
    else if (e.key.toLowerCase() === 'e' && !isDone && !isRejected) startEdit();
    else if (e.key === 'Enter' && showMeeting) goto(`/meeting/${item.meeting_id}`);
    else return;
    e.preventDefault();
  }

  const field = `h-[30px] px-2 text-sm rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--text-primary)]`;
  const button = `h-[30px] px-2.5 rounded-lg text-[0.8125rem] font-medium border border-[var(--border-subtle)] text-[var(--text-secondary)]
    hover:bg-[var(--bg-surface-hover)] hover:text-[var(--text-primary)] disabled:opacity-40 transition-colors duration-100`;
</script>

<!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions -->
<div
  role="group"
  aria-label={item.description}
  tabindex="-1"
  data-action-row
  onkeydown={handleKeydown}
  class="frame border-b border-[var(--border-soft)] hover:bg-raised focus:outline-none focus:bg-[var(--bg-surface-hover)] focus:shadow-[inset_0_0_0_1px_var(--ring)] transition-colors duration-100"
>
  {#if editing}
    <div class="flex gap-2 flex-wrap py-2 pr-2" class:pl-5={showMeeting}>
      <!-- svelte-ignore a11y_autofocus -->
      <input
        type="text" bind:value={draft.description} aria-label="Description" autofocus
        onkeydown={(e) => { if (e.key === 'Enter') saveEdit(); else if (e.key === 'Escape') cancelEdit(); }}
        class="flex-1 min-w-[16rem] {field}"
      />
      <input type="text" bind:value={draft.owner} aria-label="Owner" placeholder="Owner" class="w-36 {field}" />
      <input type="date" bind:value={draft.due_date} aria-label="Due date" class={field} />
      <button
        onclick={saveEdit}
        disabled={loading || !draft.description.trim()}
        class="h-[30px] px-3 rounded-lg text-[0.8125rem] font-medium bg-fill text-on-fill hover:bg-fill-hover disabled:opacity-40"
      >Save</button>
      <button onclick={cancelEdit} disabled={loading} class={button}>Cancel</button>
    </div>
  {:else}
    <div class="item group" class:wide={showMeeting} class:opacity-60={isRejected}>
      {#if isRejected}
        <span></span>
      {:else}
        <button
          onclick={toggleStatus}
          disabled={loading}
          class="w-4 h-4 rounded-[5px] border-[1.5px] flex items-center justify-center transition-colors duration-100
                 {isDone ? 'bg-fill border-transparent text-on-fill' : 'border-[var(--text-muted)] hover:border-[var(--accent)]'}"
          aria-label={isDone ? 'Mark as open' : 'Mark as done'}
        >
          {#if isDone}
            <svg class="w-3 h-3" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="3" d="M5 13l4 4L19 7" />
            </svg>
          {/if}
        </button>
      {/if}

      <p class="text text-sm leading-snug text-[var(--text-primary)] {isDone || isRejected ? 'line-through opacity-70' : ''}">{item.description}</p>

      <div class="meta text-[0.8125rem] text-[var(--text-secondary)]">
        {#if showMeeting}
          <span class="owner">{#if item.owner}<PersonAvatar name={item.owner} size="xs" /><span class="truncate">{item.owner}</span>{/if}</span>
        {/if}
        <span
          class="due {overdue ? 'text-[var(--warning-text)]' : showMeeting ? '' : 'text-[var(--text-muted)]'}"
          title={overdue ? 'Overdue' : undefined}
        >{#if overdue}<span class="sr-only">Overdue: </span>{/if}{formatDue(item)}</span>
        {#if showMeeting}
          <span class="meeting">
            {#if item.meeting_title}<a href="/meeting/{item.meeting_id}" title={item.meeting_title} class="hover:text-[var(--text-primary)] hover:underline">{item.meeting_title}</a>{/if}
          </span>
        {:else if item.owner}
          <PersonAvatar name={item.owner} size="xs" />
        {/if}
      </div>

      <div class="edit">
        {#if isRejected}
          <button onclick={accept} disabled={loading} class="text-[0.8125rem] text-[var(--accent)] hover:underline" title="Restore: confirms this action">Restore</button>
        {:else if !isDone}
          <button
            onclick={startEdit}
            disabled={loading}
            title="Change the text, owner or due date"
            aria-label="Edit action"
            class="text-[0.8125rem] text-[var(--text-muted)] hover:text-[var(--text-primary)]
                   opacity-0 group-hover:opacity-100 focus-visible:opacity-100 transition-opacity duration-100"
          >Edit</button>
        {/if}
      </div>
    </div>
  {/if}
</div>

<style>
  .frame { container-type: inline-size; }
  .item { display: grid; grid-template-columns: 16px minmax(0, 1fr) auto auto; column-gap: 12px; align-items: center; min-height: 38px; padding-block: 6px; }
  .meta { display: flex; align-items: center; gap: 12px; white-space: nowrap; }
  .edit { min-width: 3.25rem; text-align: right; }
  .wide { padding-inline: 20px; }
  .owner { display: flex; align-items: center; gap: 8px; min-width: 0; }
  .meeting { min-width: 0; overflow: hidden; text-overflow: ellipsis; }

  @container (min-width: 50rem) {
    .wide .owner { width: 10.5rem; }
    .wide .due { width: 6.5rem; }
    .wide .meeting { width: 15rem; }
  }
  @container (max-width: 49.99rem) {
    .wide { grid-template: 'check text edit' auto 'none meta edit' auto / 16px minmax(0, 1fr) auto; }
    .wide .text { grid-area: text; }
    .wide .meta { grid-area: meta; margin-top: 4px; }
    .wide .edit { grid-area: edit; }
  }
</style>
