<script>
  import { getMeetingTypeDisplay } from '../meetingTypes.js';

  /** @type {{ type: string }} */
  let { type = 'other' } = $props();

  const config = $derived(getMeetingTypeDisplay(type));
</script>

<span class="inline-flex items-baseline gap-[7px] min-w-0">
  <span class="shrink-0 w-2 h-2 rounded-sm self-center" style="background-color: {config.color}" aria-hidden="true"></span>
  {config.label}
</span>
