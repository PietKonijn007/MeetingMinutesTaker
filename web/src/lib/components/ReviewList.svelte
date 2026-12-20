<script>
  /**
   * Proposed actions that wait for a yes or no. One is selected, the first
   * unless another is clicked, and the keys A, E and X accept, edit and reject
   * it. After a decision the next one is selected.
   */
  import { formatDue } from '$lib/actions.js';
  import { api } from '$lib/api.js';
  import { isShortcut } from '$lib/keys.js';
  import { refreshReviewCount } from '$lib/stores/review.js';
  import { addToast } from '$lib/stores/toasts.js';
  import Key from './Key.svelte';

  /** @type {{
   *   items: Array<object>,
   *   showMeeting?: boolean,
   *   limit?: number,
   *   onUpdate?: () => void,
   *   actions?: import('svelte').Snippet  // at the right of the heading
   * }} */
  let { items, showMeeting = false, limit = 4, onUpdate, actions } = $props();

  let all = $state(false);
  let pickedId = $state(null);
  let editing = $state(false);
  let busy = $state(false);
  let draft = $state({ description: '', owner: '', due_date: '' });

  const idOf = (item) => item.action_item_id || item.id;
  const shown = $derived(all ? items : items.slice(0, limit));
  const selected = $derived(shown.find((i) => idOf(i) === pickedId) ?? shown[0]);

  function pick(item) {
    if (item === selected) return;
    editing = false;
    pickedId = idOf(item);
  }

  async function save(item, changes) {
    busy = true;
    try {
      await api.updateActionItem(idOf(item), changes);
      Object.assign(item, changes);
      onUpdate?.();
      return true;
    } catch (e) {
      addToast(`Couldn't save the action: ${e.message}`, 'error');
      return false;
    } finally {
      busy = false;
    }
  }

  async function decide(proposal_state) {
    if (busy || !selected) return;
    const item = selected;
    const next = shown[shown.indexOf(item) + 1];
    if (!(await save(item, { proposal_state }))) return;
    editing = false;
    pickedId = next ? idOf(next) : null;
    refreshReviewCount();
    // With one key it is easy to decide by accident, so say what happened.
    addToast(`${proposal_state === 'confirmed' ? 'Accepted' : 'Rejected'}: ${item.description}`, 'success');
  }

  function edit() {
    draft = {
      description: selected.description || '',
      owner: selected.owner || '',
      due_date: selected.due_date || '',
    };
    editing = true;
  }

  async function saveEdit(e) {
    e.preventDefault();
    const changes = Object.fromEntries(Object.entries(draft).map(([key, value]) => [key, value.trim()]));
    if (changes.description && (await save(selected, changes))) editing = false;
  }

  function handleKeydown(e) {
    if (editing || !selected || !isShortcut(e)) return;
    // On another row, the keys are for that row
    if (document.activeElement?.closest('[data-action-row], [data-meeting-row]')) return;
    const key = e.key.toLowerCase();
    if (key === 'a') decide('confirmed');
    else if (key === 'x') decide('rejected');
    else if (key === 'e') edit();
    else return;
    e.preventDefault();
  }

  const button = `flex items-center gap-1.5 h-[30px] pl-2.5 pr-1.5 rounded-lg text-[0.8125rem] font-medium border border-[var(--border-subtle)]
    text-[var(--text-secondary)] hover:text-[var(--text-primary)] disabled:opacity-40 transition-colors duration-100`;
  const field = `h-[30px] px-2 text-sm rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-primary)] text-[var(--text-primary)]`;
</script>

<svelte:window onkeydown={handleKeydown} />

{#if items.length}
  <section aria-label="Actions to review" class="rounded-xl border border-[var(--border-subtle)] bg-raised overflow-hidden">
    <div class="flex items-center justify-between gap-3 px-3.5 py-2.5 text-sm">
      <h2 class="font-semibold text-[var(--text-primary)]">To review <span class="ml-1 font-normal text-[var(--text-muted)]">{items.length}</span></h2>
      {@render actions?.()}
    </div>
    <ul>
      {#each shown as item (idOf(item))}
        {@const current = item === selected}
        <li class="relative border-t border-[var(--border-soft)] {current ? 'bg-[var(--bg-surface-hover)] shadow-[inset_0_0_0_1px_var(--ring)]' : 'hover:bg-[var(--bg-surface-hover)]'}">
          {#if current && editing}
            <form onsubmit={saveEdit} class="flex flex-wrap gap-2 p-3">
              <!-- svelte-ignore a11y_autofocus -->
              <input
                bind:value={draft.description} aria-label="Description" autofocus
                onkeydown={(e) => { if (e.key === 'Escape') editing = false; }}
                class="basis-full {field}"
              />
              <input bind:value={draft.owner} aria-label="Owner" placeholder="Owner" class="w-36 {field}" />
              <input type="date" bind:value={draft.due_date} aria-label="Due date" class={field} />
              <button type="submit" disabled={busy || !draft.description.trim()} class="h-[30px] px-3 rounded-lg text-[0.8125rem] font-medium bg-fill text-on-fill hover:bg-fill-hover disabled:opacity-40">Save</button>
              <button type="button" onclick={() => editing = false} class="{button} pr-2.5">Cancel</button>
            </form>
          {:else}
            <div class="flex items-center gap-x-3 gap-y-2 flex-wrap px-3.5 py-2.5">
              <!-- The text selects the row, also outside of it -->
              <button
                onclick={() => pick(item)}
                onfocus={() => pick(item)}
                data-review-item
                aria-pressed={current}
                class="flex-1 min-w-[12rem] text-left focus:outline-none {current ? '' : 'after:absolute after:inset-0'}"
              >
                <span class="block text-sm leading-snug text-[var(--text-primary)] text-pretty">{item.description}</span>
                <span class="block mt-0.5 text-[0.8125rem] text-[var(--text-muted)]">
                  {[item.owner, formatDue(item), showMeeting && item.meeting_title].filter(Boolean).join(', ')}
                </span>
              </button>
              {#if current}
                <span class="flex gap-1.5">
                  <button onclick={() => decide('confirmed')} disabled={busy} class="flex items-center gap-1.5 h-[30px] pl-2.5 pr-1.5 rounded-lg text-[0.8125rem] font-medium bg-fill text-on-fill hover:bg-fill-hover disabled:opacity-40 transition-colors duration-100">Accept<Key onFill>A</Key></button>
                  <button onclick={edit} disabled={busy} class={button}>Edit<Key>E</Key></button>
                  <button onclick={() => decide('rejected')} disabled={busy} class={button}>Reject<Key>X</Key></button>
                </span>
              {/if}
            </div>
          {/if}
        </li>
      {/each}
    </ul>
    {#if items.length > limit}
      <button onclick={() => all = !all} class="w-full px-3.5 py-2 text-left text-[0.8125rem] text-[var(--accent)] border-t border-[var(--border-soft)] hover:underline">
        {all ? 'Show fewer' : `Show all ${items.length}`}
      </button>
    {/if}
  </section>
{/if}
