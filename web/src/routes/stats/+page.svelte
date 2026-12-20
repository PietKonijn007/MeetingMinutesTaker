<script>
  import PageHeader from '$lib/components/PageHeader.svelte';
  import { onMount } from 'svelte';
  import { api } from '$lib/api.js';
  import { countOf, formatDay } from '$lib/format.js';
  import { getMeetingTypeDisplay, MEETING_TYPE_GROUPS, meetingTypeLabel } from '$lib/meetingTypes.js';
  import { theme } from '$lib/stores/theme.js';
  import LoadError from '$lib/components/LoadError.svelte';
  import Skeleton from '$lib/components/Skeleton.svelte';

  // Tab state.
  const tabs = [
    { key: 'meetings', label: 'Meetings' },
    { key: 'commitments', label: 'Commitments' },
    { key: 'topics', label: 'Topics' },
    { key: 'sentiment', label: 'Sentiment' },
    { key: 'effectiveness', label: 'Effectiveness' },
  ];
  let activeTab = $state('meetings');

  // Existing panel 0 (meetings overview) state.
  let stats = $state(null);
  let meetingsOverTime = $state(null);
  let byType = $state(null);
  let actionVelocity = $state(null);
  let loading = $state(true);

  let meetingsChart = $state(null);
  let typeChart = $state(null);
  let velocityChart = $state(null);

  let meetingsCanvas = $state(null);
  let typeCanvas = $state(null);
  let velocityCanvas = $state(null);

  // ANA-1 panel state.
  let commitments = $state(null);
  let commitmentsLoading = $state(false);
  let topics = $state(null);
  let topicsLoading = $state(false);
  let sentiment = $state(null);
  let sentimentLoading = $state(false);
  let sentimentChart = $state(null);
  let sentimentCanvas = $state(null);
  let effectiveness = $state(null);
  let effectivenessLoading = $state(false);

  // Why a tab has nothing to show: { meetings: 'Failed to fetch', … }
  let errors = $state({});

  async function loadStats() {
    loading = true;
    try {
      [stats, meetingsOverTime, byType, actionVelocity] = await Promise.all([
        api.getStats(),
        api.getMeetingsOverTime(),
        api.getByType(),
        api.getActionVelocity()
      ]);
      errors.meetings = '';
    } catch (e) {
      errors.meetings = e.message || 'Unknown error';
    } finally {
      loading = false;
    }
  }

  async function loadCommitments() {
    if (commitments !== null) return;
    commitmentsLoading = true;
    try {
      commitments = await api.getStatsCommitments({ days: 90 });
      errors.commitments = '';
    } catch (e) {
      errors.commitments = e.message || 'Unknown error';
    } finally {
      commitmentsLoading = false;
    }
  }

  async function loadTopics() {
    if (topics !== null) return;
    topicsLoading = true;
    try {
      topics = await api.getStatsUnresolvedTopics({ min_count: 3 });
      errors.topics = '';
    } catch (e) {
      errors.topics = e.message || 'Unknown error';
    } finally {
      topicsLoading = false;
    }
  }

  async function loadSentiment() {
    if (sentiment !== null) return;
    sentimentLoading = true;
    try {
      sentiment = await api.getStatsSentiment({ days: 90 });
      errors.sentiment = '';
    } catch (e) {
      errors.sentiment = e.message || 'Unknown error';
    } finally {
      sentimentLoading = false;
      setTimeout(initSentimentChart, 50);
    }
  }

  async function loadEffectiveness() {
    if (effectiveness !== null) return;
    effectivenessLoading = true;
    try {
      effectiveness = await api.getStatsEffectiveness({});
      errors.effectiveness = '';
    } catch (e) {
      errors.effectiveness = e.message || 'Unknown error';
    } finally {
      effectivenessLoading = false;
    }
  }

  async function loadMeetingsTab() {
    await loadStats();
    setTimeout(initCharts, 100);
  }

  const loaders = {
    meetings: loadMeetingsTab, commitments: loadCommitments, topics: loadTopics,
    sentiment: loadSentiment, effectiveness: loadEffectiveness,
  };

  // Share of the meetings of a type, per question. "Good" is high, except for
  // what stayed open.
  const EFFECTIVENESS = [
    { key: 'had_clear_agenda_pct', label: 'Clear agenda' },
    { key: 'decisions_made_pct', label: 'Decisions made' },
    { key: 'action_items_assigned_pct', label: 'Actions assigned' },
    { key: 'unresolved_items_pct', label: 'Left something open', color: 'var(--warning)' },
  ];

  const SENTIMENT = { 1: 'Positive', 0.7: 'Constructive', 0.5: 'Neutral', 0.3: 'Tense', 0: 'Negative' };
  const shortDay = (value) => formatDay(value?.slice(0, 10), { month: 'short', day: 'numeric' });

  async function loadChartLibrary() {
    const { Chart, registerables } = await import('chart.js');
    Chart.register(...registerables);
    Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
    Chart.defaults.font.size = 12;
    return Chart;
  }

  function getChartColors() {
    // A canvas can't use var(), so pass on the values app.css has now.
    const accent = cssColor('var(--accent)');
    return {
      text: cssColor('var(--text-primary)'),
      textMuted: cssColor('var(--text-muted)'),
      grid: cssColor('var(--border-subtle)'),
      accent,
      accentBg: `${accent}20`, // 12% opaque
      success: cssColor('var(--success)'),
      warning: cssColor('var(--warning)'),
      danger: cssColor('var(--danger)')
    };
  }

  /** "#1a2b3c" for "var(--name)", in the current theme. */
  function cssColor(variable) {
    const name = variable.slice(4, -1);
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  // By type: a bar per type, most meetings first, in the color of its group.
  const typeRows = $derived(
    (byType?.distribution ?? [])
      .map((d) => ({
        count: d.count,
        ...getMeetingTypeDisplay(d.meeting_type),
        label: meetingTypeLabel(d.meeting_type),
      }))
      .sort((a, b) => b.count - a.count || a.label.localeCompare(b.label))
  );
  const typeGroups = $derived(
    MEETING_TYPE_GROUPS
      .map(({ group, items }) => ({ group, color: items[0].color }))
      .filter(({ group }) => typeRows.some((r) => r.group === group))
  );

  async function initCharts() {
    const Chart = await loadChartLibrary();
    const colors = getChartColors();

    meetingsChart?.destroy();
    typeChart?.destroy();
    velocityChart?.destroy();

    if (meetingsCanvas && meetingsOverTime) {
      const data = meetingsOverTime.series || [];
      meetingsChart = new Chart(meetingsCanvas, {
        type: 'line',
        data: {
          labels: data.map((d) => shortDay(d.week)),
          datasets: [{
            label: 'Meetings',
            data: data.map((d) => d.count),
            borderColor: colors.accent,
            backgroundColor: colors.accentBg,
            fill: true,
            pointRadius: 3,
            pointHoverRadius: 5
          }]
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { display: false } },
          scales: {
            x: { grid: { display: false }, ticks: { color: colors.textMuted, maxRotation: 0, autoSkipPadding: 16 } },
            y: { grid: { color: colors.grid }, ticks: { color: colors.textMuted, precision: 0 }, beginAtZero: true }
          }
        }
      });
    }

    if (typeCanvas && byType) {
      typeChart = new Chart(typeCanvas, {
        type: 'bar',
        data: {
          labels: typeRows.map((r) => r.label),
          datasets: [{
            label: 'Meetings',
            data: typeRows.map((r) => r.count),
            backgroundColor: typeRows.map((r) => cssColor(r.color)),
            borderRadius: 4,
            maxBarThickness: 12
          }]
        },
        options: {
          indexAxis: 'y',
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { display: false } },
          scales: {
            x: { grid: { color: colors.grid }, ticks: { color: colors.textMuted, precision: 0 }, beginAtZero: true },
            y: { grid: { display: false }, ticks: { color: colors.text, autoSkip: false } }
          }
        }
      });
    }

    if (velocityCanvas && actionVelocity) {
      const data = actionVelocity.series || [];
      velocityChart = new Chart(velocityCanvas, {
        type: 'line',
        data: {
          labels: data.map((d) => shortDay(d.week)),
          datasets: [
            {
              label: 'Created',
              data: data.map((d) => d.created),
              borderColor: colors.accent,
              backgroundColor: 'transparent',
              pointRadius: 3
            },
            {
              label: 'Completed',
              data: data.map((d) => d.completed),
              borderColor: colors.success,
              backgroundColor: 'transparent',
              pointRadius: 3
            }
          ]
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { labels: { color: colors.text } } },
          scales: {
            x: { grid: { display: false }, ticks: { color: colors.textMuted, maxRotation: 0, autoSkipPadding: 16 } },
            y: { grid: { color: colors.grid }, ticks: { color: colors.textMuted, precision: 0 }, beginAtZero: true }
          }
        }
      });
    }
  }

  async function initSentimentChart() {
    if (!sentimentCanvas || !sentiment) return;
    const Chart = await loadChartLibrary();
    const colors = getChartColors();
    sentimentChart?.destroy();
    const data = sentiment.series || [];
    sentimentChart = new Chart(sentimentCanvas, {
      type: 'line',
      data: {
        labels: data.map(p => shortDay(p.date)),
        datasets: [{
          label: 'Sentiment',
          data: data.map(p => p.sentiment_score),
          borderColor: colors.accent,
          backgroundColor: colors.accentBg,
          fill: true,
          pointRadius: 4,
        }]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: { display: false },
          tooltip: { callbacks: { label: (item) => SENTIMENT[item.parsed.y] ?? item.formattedValue } },
        },
        scales: {
          x: { grid: { display: false }, ticks: { color: colors.textMuted, maxRotation: 0, autoSkipPadding: 16 } },
          y: {
            grid: { color: colors.grid },
            ticks: { color: colors.textMuted, callback: (value) => SENTIMENT[value] },
            afterBuildTicks: (axis) => { axis.ticks = Object.keys(SENTIMENT).map(Number).sort().map((value) => ({ value })); },
            min: 0, max: 1,
          }
        }
      }
    });
  }

  function setTab(key) {
    activeTab = key;
    if (key === 'meetings') setTimeout(initCharts, 50);
    else loaders[key]();
  }

  onMount(loadMeetingsTab);

  // Re-init main charts when theme changes.
  $effect(() => {
    $theme;
    if (!loading && activeTab === 'meetings') {
      setTimeout(initCharts, 50);
    }
    if (activeTab === 'sentiment') setTimeout(initSentimentChart, 50);
  });

  function sparkline(values) {
    if (!values || !values.length) return '';
    const max = Math.max(1, ...values);
    const w = 60;
    const h = 16;
    const step = w / (values.length - 1 || 1);
    const pts = values.map((v, i) => `${(i * step).toFixed(1)},${(h - (v / max) * h).toFixed(1)}`).join(' ');
    return `<polyline points="${pts}" fill="none" stroke="currentColor" stroke-width="1.4"/>`;
  }
</script>

<PageHeader title="Stats" />

<div class="max-w-[1060px] mx-auto">

  <!-- Tab bar -->
  <div class="flex gap-1 mb-6 overflow-x-auto">
    {#each tabs as tab}
      <button
        onclick={() => setTab(tab.key)}
        aria-current={activeTab === tab.key ? 'true' : undefined}
        class="h-[30px] px-2.5 rounded-lg text-[0.8125rem] whitespace-nowrap transition-colors
               {activeTab === tab.key
                 ? 'bg-[var(--bg-surface-hover)] font-medium text-[var(--text-primary)]'
                 : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'}"
      >
        {tab.label}
      </button>
    {/each}
  </div>

  {#if errors[activeTab]}
    <LoadError what="the stats" message={errors[activeTab]} onRetry={loaders[activeTab]} />
  {:else if activeTab === 'meetings'}
    {#if loading}
      <div class="grid grid-cols-2 md:grid-cols-4 gap-4 mb-8">
        {#each Array(4) as _}
          <Skeleton type="card" />
        {/each}
      </div>
    {:else}
      <div class="grid grid-cols-2 md:grid-cols-4 gap-4 mb-8">
        <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg p-5 text-center">
          <div class="text-3xl font-semibold text-[var(--text-primary)]">{stats?.total_meetings ?? 0}</div>
          <div class="text-xs text-[var(--text-muted)] mt-1">Total Meetings</div>
        </div>
        <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg p-5 text-center">
          <div class="text-3xl font-semibold text-[var(--text-primary)]">{stats?.meetings_this_week ?? 0}</div>
          <div class="text-xs text-[var(--text-muted)] mt-1">This Week</div>
        </div>
        <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg p-5 text-center">
          <div class="text-3xl font-semibold text-[var(--text-primary)]">{stats?.open_actions ?? 0}</div>
          <div class="text-xs text-[var(--text-muted)] mt-1">Open Actions</div>
        </div>
        <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg p-5 text-center">
          <div class="text-3xl font-semibold text-[var(--text-primary)]">{Math.round(stats?.avg_duration_minutes ?? 0)} min</div>
          <div class="text-xs text-[var(--text-muted)] mt-1">Average Duration</div>
        </div>
      </div>

      <div class="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg p-5">
          <h3 class="text-sm font-semibold text-[var(--text-primary)] mb-4">Meetings Over Time</h3>
          <div class="h-64"><canvas bind:this={meetingsCanvas}></canvas></div>
        </div>
        <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg p-5">
          <h3 class="text-sm font-semibold text-[var(--text-primary)] mb-4">By Type</h3>
          <div class="flex flex-wrap gap-x-4 gap-y-1 mb-3 text-xs text-[var(--text-secondary)]">
            {#each typeGroups as { group, color } (group)}
              <span class="inline-flex items-center gap-1.5">
                <span class="w-2 h-2 rounded-full" style="background-color: {color};"></span>
                {group}
              </span>
            {/each}
          </div>
          <div style="height: {Math.max(220, typeRows.length * 20 + 32)}px"><canvas bind:this={typeCanvas}></canvas></div>
        </div>
        <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg p-5 lg:col-span-2">
          <h3 class="text-sm font-semibold text-[var(--text-primary)] mb-4">Action Items per Week</h3>
          <div class="h-64"><canvas bind:this={velocityCanvas}></canvas></div>
        </div>
      </div>
    {/if}

  {:else if activeTab === 'commitments'}
    <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg p-5">
      <h3 class="text-sm font-semibold text-[var(--text-primary)] mb-4">Commitment Completion (90 days)</h3>
      {#if commitmentsLoading}
        <Skeleton type="text" lines={4} />
      {:else if commitments?.persons?.length}
        <table class="w-full text-sm">
          <thead class="text-[0.8125rem] text-[var(--text-muted)] [&_th]:font-medium">
            <tr>
              <th class="text-left py-2">Person</th>
              <th class="text-right py-2">Assigned</th>
              <th class="text-right py-2">Completed</th>
              <th class="text-right py-2">Overdue</th>
              <th class="text-right py-2">Rate</th>
              <th class="text-right py-2">Completed, last 12 weeks</th>
            </tr>
          </thead>
          <tbody>
            {#each commitments.persons as p}
              <tr class="border-t border-[var(--border-subtle)]">
                <td class="py-2 text-[var(--text-primary)]">{p.name}</td>
                <td class="py-2 text-right">{p.assigned}</td>
                <td class="py-2 text-right">{p.completed}</td>
                <td class="py-2 text-right {p.overdue > 0 ? 'text-[var(--danger-text)]' : ''}">{p.overdue}</td>
                <td class="py-2 text-right">{(p.completion_rate * 100).toFixed(0)}%</td>
                <td class="py-2 text-right text-[var(--accent)]">
                  <svg viewBox="0 0 60 16" class="inline-block" width="60" height="16">{@html sparkline(p.sparkline)}</svg>
                </td>
              </tr>
            {/each}
          </tbody>
        </table>
      {:else}
        <div class="text-sm text-[var(--text-muted)]">No action items in this window.</div>
      {/if}
    </div>

  {:else if activeTab === 'topics'}
    <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg p-5">
      <h3 class="text-sm font-semibold text-[var(--text-primary)] mb-4">Recurring Unresolved Topics</h3>
      {#if topicsLoading}
        <Skeleton type="text" lines={4} />
      {:else if topics?.disabled_reason}
        <div class="text-sm text-[var(--text-muted)]">
          {topics.disabled_reason} The other tabs still work.
        </div>
      {:else if topics?.clusters?.length}
        <ul class="space-y-3">
          {#each topics.clusters as c}
            <li class="border border-[var(--border-subtle)] rounded-lg p-3 bg-[var(--bg-surface-hover)]">
              <div class="text-[var(--text-primary)] font-medium">{c.topic_summary}</div>
              <div class="text-xs text-[var(--text-muted)] mt-1">
                {countOf(c.meeting_count, 'meeting')}, first on {formatDay(c.first_mentioned)}, last on {formatDay(c.last_mentioned)}
              </div>
              <div class="flex gap-2 mt-2 flex-wrap">
                {#each c.meeting_ids as mid, i}
                  <a href="/meeting/{mid}" class="text-xs text-[var(--accent)] hover:underline">
                    Meeting {i + 1}
                  </a>
                {/each}
              </div>
            </li>
          {/each}
        </ul>
      {:else}
        <div class="text-sm text-[var(--text-muted)]">
          Nothing here yet. A topic appears when it stayed open in three or more meetings.
        </div>
      {/if}
    </div>

  {:else if activeTab === 'sentiment'}
    <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg p-5">
      <h3 class="text-sm font-semibold text-[var(--text-primary)] mb-4">Sentiment Over Time</h3>
      {#if sentimentLoading}
        <Skeleton type="text" lines={4} />
      {:else if sentiment?.series?.length}
        <div class="h-64"><canvas bind:this={sentimentCanvas}></canvas></div>
      {:else}
        <div class="text-sm text-[var(--text-muted)]">No sentiment data in this window yet.</div>
      {/if}
    </div>

  {:else if activeTab === 'effectiveness'}
    <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg p-5">
      <h3 class="text-sm font-semibold text-[var(--text-primary)] mb-4">Meeting-Type Effectiveness</h3>
      {#if effectivenessLoading}
        <Skeleton type="text" lines={4} />
      {:else if effectiveness?.types?.length}
        <table class="w-full text-sm">
          <thead class="text-[0.8125rem] text-[var(--text-muted)] [&_th]:font-medium">
            <tr>
              <th class="text-left font-medium py-2 pr-4">Meeting type</th>
              <th class="text-right font-medium py-2 pr-6">Meetings</th>
              {#each EFFECTIVENESS as column}
                <th class="text-left font-medium py-2 pr-4 w-[17%]">{column.label}</th>
              {/each}
            </tr>
          </thead>
          <tbody>
            {#each effectiveness.types as row (row.type)}
              <tr class="border-t border-[var(--border-subtle)]">
                <td class="py-2 pr-4 text-[var(--text-primary)]">
                  <span class="inline-block w-2 h-2 mr-1.5 rounded-full" style="background-color: {getMeetingTypeDisplay(row.type).color}"></span>
                  {meetingTypeLabel(row.type)}
                </td>
                <td class="py-2 pr-6 text-right tabular-nums text-[var(--text-secondary)]">{row.meeting_count}</td>
                {#if row.meetings_with_data === 0}
                  <td colspan={EFFECTIVENESS.length} class="py-2 text-[var(--text-muted)]">No minutes with this information yet</td>
                {:else}
                  {#each EFFECTIVENESS as column}
                    {@const percent = Math.round((row[column.key] || 0) * 100)}
                    <td class="py-2 pr-4">
                      <div class="flex items-center gap-2">
                        <div class="flex-1 h-1.5 rounded-full bg-[var(--bg-surface-hover)]" aria-hidden="true">
                          <div class="h-full rounded-full" style="width: {percent}%; background-color: {column.color ?? 'var(--accent)'}"></div>
                        </div>
                        <span class="w-10 text-right text-xs tabular-nums text-[var(--text-secondary)]">{percent}%</span>
                      </div>
                    </td>
                  {/each}
                {/if}
              </tr>
            {/each}
          </tbody>
        </table>
      {:else}
        <div class="text-sm text-[var(--text-muted)]">No effectiveness data yet.</div>
      {/if}
    </div>
  {/if}
</div>
