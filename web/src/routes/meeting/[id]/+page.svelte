<script>
  import { page } from '$app/stores';
  import MeetingDetail from '$lib/components/MeetingDetail.svelte';

  const id = $derived($page.params.id);
</script>

<!-- Scrolls by itself, without padding, so the tabs can stay right at the top -->
<div class="h-[calc(100%+4.5rem)] -mx-8 -my-9 overflow-y-auto">
  <div class="max-w-4xl mx-auto p-6">
    <a href="/" class="inline-flex items-center gap-1.5 text-sm text-[var(--text-secondary)] hover:text-[var(--text-primary)] mb-4 transition-colors">
      <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 19l-7-7 7-7"/>
      </svg>
      Back to meetings
    </a>

    <MeetingDetail meetingId={id} />
  </div>
</div>
