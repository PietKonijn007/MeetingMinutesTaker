<script>
  import PageHeader from '$lib/components/PageHeader.svelte';
  import { onMount } from 'svelte';
  import { beforeNavigate, goto } from '$app/navigation';
  import { page } from '$app/stores';
  import { api, setStoredApiKey, getStoredApiKey } from '$lib/api.js';
  import { recording } from '$lib/stores/recording.js';
  import { theme } from '$lib/stores/theme.js';
  import { addToast } from '$lib/stores/toasts.js';
  import ConfirmModal from '$lib/components/ConfirmModal.svelte';
  import LoadError from '$lib/components/LoadError.svelte';
  import Skeleton from '$lib/components/Skeleton.svelte';

  // Sections, opened with ?section=… in the address.
  const SECTIONS = [
    { key: 'general', label: 'General' },
    { key: 'recording', label: 'Recording' },
    { key: 'ai', label: 'AI model' },
    { key: 'minutes', label: 'Minutes' },
    { key: 'storage', label: 'Storage & backup' },
    { key: 'security', label: 'Security' },
    { key: 'export', label: 'Export' },
    { key: 'advanced', label: 'Advanced' },
  ];
  const section = $derived.by(() => {
    const asked = $page.url.searchParams.get('section');
    return SECTIONS.some((s) => s.key === asked) ? asked : 'general';
  });
  const showSection = (key) => goto(`?section=${key}`, { replaceState: true, keepFocus: true });
  $effect(() => {
    section;
    document.querySelector('main')?.scrollTo(0, 0);
  });

  let config = $state(null);
  let loading = $state(true);
  let loadError = $state('');
  let saving = $state(false);
  let audioDevices = $state([]);

  // Local editable state — maps to AppConfig fields
  let recording_device = $state('auto');
  let recording_sample_rate = $state(16000);
  let recording_silence_minutes = $state(15);
  let transcription_engine = $state('whisper');
  let transcription_model = $state('medium');
  let diarization_enabled = $state(true);
  // Diarization backend selection (pluggable architecture)
  let diarization_engine = $state('pyannote');               // pyannote | pyannote-ai | pyannote-mlx
  let diarization_model = $state('pyannote/speaker-diarization-community-1');
  let diarization_pyannote_ai_tier = $state('community-1');  // community-1 | precision-2
  let diarization_pyannote_ai_api_key_env = $state('PYANNOTEAI_API_KEY');
  let diarization_pyannote_ai_api_key_input = $state('');    // not bound to config — write-only
  let diarization_pyannote_ai_key_status = $state({ is_set: false, preview: null });
  let saving_pyannote_key = $state(false);
  let diarization_pyannote_mlx_embedding_model = $state('mlx-community/wespeaker-voxceleb-resnet34-LM');
  let diarization_fallback_to_local = $state(true);   // auto-fall-back to local pyannote on cloud failures

  // Hardware info & local AI status
  let hardware_info = $state(null);
  let hardware_loading = $state(false);
  let transcription_engines = $state([]);
  let llm_provider = $state('anthropic');
  let llm_model = $state('claude-sonnet-4-6');
  let llm_temperature = $state(0.2);
  let llm_max_tokens = $state(4096);
  let pipeline_mode = $state('automatic');
  let storage_db_path = $state('~/MeetingMinutesTaker/db/meetings.db');
  let storage_data_dir = $state('~/MeetingMinutesTaker/data');
  // Resolved (expanded) absolute paths fetched from /api/config/resolved-paths.
  // Shown beneath the input as a "Resolves to: ..." line so the user can
  // confirm tilde expansion lands where they expect on this machine.
  let storage_db_path_resolved = $state('');
  let storage_data_dir_resolved = $state('');
  let storage_db_path_is_relative = $state(false);

  // Reject relative paths in the form before we ever round-trip to the API.
  // Mirrors backend validation in api/routes/config.py.
  function pathFieldError(value) {
    if (typeof value !== 'string' || !value.trim()) return 'Required.';
    const v = value.trim();
    if (!v.startsWith('/') && !v.startsWith('~')) {
      return 'Must be an absolute path (/Users/you/...) or start with ~.';
    }
    return '';
  }
  let storage_db_path_error = $derived(pathFieldError(storage_db_path));
  let storage_data_dir_error = $derived(pathFieldError(storage_data_dir));

  // Backup settings
  let backup_enabled = $state(true);
  let backup_dir = $state('backups');
  let backup_interval = $state(1);
  let backup_offsite_dir = $state('');
  let backup_offsite_audio = $state(true);
  let offsite_status = $state(null);
  let backups = $state([]);
  let backing_up = $state(false);

  // Retention settings
  let retention_audio_days = $state(90);
  let retention_transcript_days = $state(-1);
  let retention_minutes_days = $state(-1);
  let retention_backup_days = $state(30);
  let retention_status = $state(null);
  let cleaning_up = $state(false);

  // Security settings
  let security_mcp_read_only = $state(false);
  let security_encryption_enabled = $state(false);
  // Write-only, like the API key: the server only tells whether one is set.
  let security_encryption_key_input = $state('');
  let security_encryption_key_set = $state(false);
  let security_encryption_key_visible = $state(false);
  let saving_encryption_key = $state(false);
  let replaceKeyOpen = $state(false);
  let security_api_key_input = $state('');
  let security_api_key_status = $state({ is_set: false, preview: null });
  let saving_api_key = $state(false);

  // User identity
  let user_person_id = $state('');
  let user_name = $state('');
  let user_role = $state('');
  let people_list = $state([]);

  // Performance settings
  let perf_pytorch_mps_fallback = $state(true);
  let generating_key = $state(false);

  // Obsidian settings
  let obsidian_enabled = $state(false);
  let obsidian_vault_path = $state('');
  let testing_obsidian = $state(false);

  // Transcription extras
  let transcription_custom_vocabulary = $state('');

  // LLM extras
  let llm_fallback_provider = $state('');           // '' = disabled
  let llm_fallback_model = $state('');
  let llm_fallback_temperature = $state(null);      // null = inherit from primary
  let llm_fallback_max_tokens = $state(null);
  let llm_fallback_retry_attempts = $state(null);
  let llm_fallback_timeout_seconds = $state(null);
  let llm_fallback_custom_model = $state('');
  let fallback_provider_models = $state([]);
  let fallback_models_loading = $state(false);
  let fallback_models_warning = $state('');
  let fallback_models_source = $state('');
  let llm_retry_attempts = $state(3);
  let llm_timeout_seconds = $state(120);
  let llm_ollama_base_url = $state('http://localhost:11434');
  let llm_ollama_timeout_seconds = $state(300);
  let llm_oai_compat_base_url = $state('http://localhost:1234/v1');
  let llm_oai_compat_api_key_env = $state('');
  let llm_oai_compat_timeout_seconds = $state(300);

  // Minutes generation (non-LLM)
  let gen_length_mode = $state('concise');
  let gen_generate_email_draft = $state(true);
  let gen_confidentiality_default = $state('auto');
  let gen_close_acknowledged_actions = $state(true);
  let gen_prior_actions_lookback = $state(5);
  let gen_vendors_text = $state('');                // newline-separated
  let gen_templates_dir = $state('templates');

  // Briefing
  let brief_summarize_with_llm = $state(false);

  // Notifications
  let notifications_enabled = $state(null);         // null = auto
  let notifications_sound = $state(true);
  let notifications_click_url_base = $state('http://localhost:8080/meeting');

  // Export
  let export_default_out_dir = $state('data/exports');

  // Advanced (requires service restart)
  let log_level = $state('INFO');
  let api_host = $state('127.0.0.1');
  let api_port = $state(8080);
  let api_cors_text = $state('');                   // newline-separated
  let disk_default_planned_minutes = $state(60);
  let disk_flac_compression_factor = $state(0.6);
  let disk_watchdog_interval_seconds = $state(30);
  let disk_watchdog_graceful_stop_factor = $state(0.5);

  // Custom models (successfully used, loaded from API)
  let custom_models = $state({ anthropic: [], openai: [], openrouter: [], ollama: [] });
  let llm_custom_model = $state('');  // text input for typing a custom model

  // Dynamic model list from provider APIs
  let provider_models = $state([]);
  let models_loading = $state(false);
  let models_source = $state('');      // 'api', 'cache', 'fallback'
  let models_warning = $state('');
  let models_fetch_id = $state(0);     // race condition guard
  let fallback_models_fetch_id = $state(0);

  function formatModelLabel(m) {
    let label = m.name || m.id;
    if (m.pricing) {
      label += `  —  $${m.pricing.prompt} / $${m.pricing.completion} per 1M tokens`;
    }
    if (m.context_length) {
      const ctx = m.context_length >= 1000000
        ? `${(m.context_length / 1000000).toFixed(1)}M`
        : m.context_length >= 1000
          ? `${Math.round(m.context_length / 1000)}K`
          : `${m.context_length}`;
      label += `  —  ${ctx} context`;
    }
    return label;
  }

  function groupModelsByProvider(models) {
    const groups = {};
    for (const m of models) {
      const slash = m.id.indexOf('/');
      const group = slash > 0 ? m.id.substring(0, slash) : 'Other';
      if (!groups[group]) groups[group] = [];
      groups[group].push(m);
    }
    return Object.entries(groups).sort(([a], [b]) => a.localeCompare(b));
  }

  async function loadOffsiteStatus() {
    try {
      offsite_status = await api.getOffsiteBackup();
    } catch (_) {
      offsite_status = null;
    }
  }

  async function loadHardwareInfo() {
    hardware_loading = true;
    try {
      hardware_info = await api.request('/config/hardware');
    } catch (_) {
      hardware_info = null;
    } finally {
      hardware_loading = false;
    }
  }

  async function loadTranscriptionEngines() {
    try {
      const result = await api.request('/config/transcription-engines');
      transcription_engines = result.engines || [];
    } catch (_) {
      transcription_engines = [];
    }
  }

  async function loadProviderModels(provider, refresh = false) {
    const fetchId = ++models_fetch_id;
    models_loading = true;
    models_warning = '';
    try {
      const result = await api.getProviderModels(provider, refresh);
      // Guard against race condition if provider changed during fetch
      if (fetchId !== models_fetch_id) return;
      provider_models = result.models || [];
      models_source = result.source || '';
      models_warning = result.warning || '';
    } catch (e) {
      if (fetchId !== models_fetch_id) return;
      provider_models = [];
      models_source = 'error';
      models_warning = e.message;
    } finally {
      if (fetchId === models_fetch_id) {
        models_loading = false;
      }
    }
  }

  async function loadFallbackProviderModels(provider, refresh = false) {
    if (!provider) {
      fallback_provider_models = [];
      return;
    }
    const fetchId = ++fallback_models_fetch_id;
    fallback_models_loading = true;
    fallback_models_warning = '';
    try {
      const result = await api.getProviderModels(provider, refresh);
      if (fetchId !== fallback_models_fetch_id) return;
      fallback_provider_models = result.models || [];
      fallback_models_source = result.source || '';
      fallback_models_warning = result.warning || '';
    } catch (e) {
      if (fetchId !== fallback_models_fetch_id) return;
      fallback_provider_models = [];
      fallback_models_source = 'error';
      fallback_models_warning = e.message;
    } finally {
      if (fetchId === fallback_models_fetch_id) {
        fallback_models_loading = false;
      }
    }
  }

  async function loadConfig() {
    loading = true;
    loadError = '';
    try {
      const [cfg, devices] = await Promise.allSettled([
        api.getConfig(),
        api.getAudioDevices()
      ]);
      // Without the settings the form would show defaults, and saving those
      // would overwrite the real ones.
      if (cfg.status === 'rejected') throw cfg.reason;

      if (cfg.status === 'fulfilled') {
        config = cfg.value;
        // Map from AppConfig structure: config.config.{section}
        const c = config.config || config || {};
        const r = c.recording || {};
        const t = c.transcription || {};
        const d = c.diarization || {};
        const g = c.generation || {};
        const llm = g.llm || {};
        const p = c.pipeline || {};
        const st = c.storage || {};

        const u = c.user || {};
        user_person_id = u.person_id || '';
        user_name = u.name || '';
        user_role = u.role || '';

        // Fetch people for the identity dropdown (best-effort)
        try {
          const ppl = await api.getPeople(200);
          people_list = Array.isArray(ppl) ? ppl : (ppl.items || []);
        } catch (_e) { people_list = []; }

        recording_device = r.audio_device || 'auto';
        recording_sample_rate = r.sample_rate || 16000;
        recording_silence_minutes = r.stop_after_silence_minutes ?? 15;
        transcription_engine = t.primary_engine || 'whisper';
        transcription_model = t.whisper_model || 'medium';
        diarization_enabled = d.enabled !== false;
        diarization_engine = d.engine || 'pyannote';
        diarization_model = d.model || 'pyannote/speaker-diarization-community-1';
        const dai = d.pyannote_ai || {};
        diarization_pyannote_ai_tier = dai.tier || 'community-1';
        diarization_pyannote_ai_api_key_env = dai.api_key_env || 'PYANNOTEAI_API_KEY';
        const dmlx = d.pyannote_mlx || {};
        diarization_pyannote_mlx_embedding_model = dmlx.embedding_model || 'mlx-community/wespeaker-voxceleb-resnet34-LM';
        diarization_fallback_to_local = d.fallback_to_local !== false;
        llm_provider = llm.primary_provider || 'anthropic';
        llm_model = llm.model || 'claude-sonnet-4-6';
        llm_temperature = llm.temperature ?? 0.2;
        llm_max_tokens = llm.max_output_tokens || 4096;
        pipeline_mode = p.mode || 'automatic';
        storage_db_path = st.sqlite_path || '~/MeetingMinutesTaker/db/meetings.db';
        storage_data_dir = c.data_dir || '~/MeetingMinutesTaker/data';

        // Fetch the server-side resolved (expanded) versions of these paths
        // so the user sees what the running app actually points at. Best-effort
        // — endpoint failure should not block the rest of the settings load.
        try {
          const rp = await api.getResolvedPaths();
          storage_db_path_resolved = rp?.storage?.sqlite_path?.resolved || '';
          storage_data_dir_resolved = rp?.data_dir?.resolved || '';
          storage_db_path_is_relative = !!rp?.storage?.sqlite_path?.is_relative;
        } catch (_e) {
          // Old server without the endpoint — leave the resolved hints blank.
        }

        const bk = c.backup || {};
        backup_enabled = bk.enabled !== false;
        backup_dir = bk.backup_dir || 'backups';
        backup_interval = bk.interval_hours || 1;
        backup_offsite_dir = bk.offsite_dir || '';
        backup_offsite_audio = bk.offsite_include_audio !== false;

        const sec = c.security || {};
        security_encryption_enabled = sec.encryption_enabled === true;
        security_encryption_key_set = config.keys_set?.encryption_key === true;
        security_mcp_read_only = c.mcp?.read_only === true;

        const ob = c.obsidian || {};
        obsidian_enabled = ob.enabled === true;
        obsidian_vault_path = ob.vault_path || '';

        const ret = c.retention || {};
        retention_audio_days = ret.audio_days ?? 90;
        retention_transcript_days = ret.transcript_days ?? -1;
        retention_minutes_days = ret.minutes_days ?? -1;
        retention_backup_days = ret.backup_days ?? 30;

        const perf = c.performance || {};
        perf_pytorch_mps_fallback = perf.pytorch_mps_fallback !== false;

        // Transcription extras
        transcription_custom_vocabulary = t.custom_vocabulary ?? '';

        // LLM extras
        llm_fallback_provider = llm.fallback_provider ?? '';
        llm_fallback_model = llm.fallback_model ?? '';
        llm_fallback_temperature = llm.fallback_temperature ?? null;
        llm_fallback_max_tokens = llm.fallback_max_output_tokens ?? null;
        llm_fallback_retry_attempts = llm.fallback_retry_attempts ?? null;
        llm_fallback_timeout_seconds = llm.fallback_timeout_seconds ?? null;
        llm_retry_attempts = llm.retry_attempts ?? 3;
        llm_timeout_seconds = llm.timeout_seconds ?? 120;
        const ol = llm.ollama || {};
        llm_ollama_base_url = ol.base_url || 'http://localhost:11434';
        llm_ollama_timeout_seconds = ol.timeout_seconds ?? 300;
        const oc = llm.openai_compatible || {};
        llm_oai_compat_base_url = oc.base_url || 'http://localhost:1234/v1';
        llm_oai_compat_api_key_env = oc.api_key_env || '';
        llm_oai_compat_timeout_seconds = oc.timeout_seconds ?? 300;

        // Minutes generation (non-LLM)
        gen_length_mode = g.length_mode || 'concise';
        gen_generate_email_draft = g.generate_email_draft !== false;
        gen_confidentiality_default = g.confidentiality_default || 'auto';
        gen_close_acknowledged_actions = g.close_acknowledged_actions !== false;
        gen_prior_actions_lookback = g.prior_actions_lookback_meetings ?? 5;
        gen_vendors_text = Array.isArray(g.vendors) ? g.vendors.join('\n') : '';
        gen_templates_dir = g.templates_dir || 'templates';

        // Briefing
        const br = c.brief || {};
        brief_summarize_with_llm = br.summarize_with_llm === true;

        // Notifications
        const nt = c.notifications || {};
        notifications_enabled = nt.enabled;           // may be null for auto
        notifications_sound = nt.sound !== false;
        notifications_click_url_base = nt.click_url_base || 'http://localhost:8080/meeting';

        // Export
        const ex = c.export || {};
        export_default_out_dir = ex.default_out_dir || 'data/exports';

        // Advanced
        log_level = c.log_level || 'INFO';
        const ap = c.api || {};
        api_host = ap.host || '127.0.0.1';
        api_port = ap.port || 8080;
        api_cors_text = Array.isArray(ap.cors_origins) ? ap.cors_origins.join('\n') : '';
        const dk = c.disk || {};
        disk_default_planned_minutes = dk.default_planned_minutes ?? 60;
        disk_flac_compression_factor = dk.flac_compression_factor ?? 0.6;
        disk_watchdog_interval_seconds = dk.watchdog_interval_seconds ?? 30;
        disk_watchdog_graceful_stop_factor = dk.watchdog_graceful_stop_factor ?? 0.5;
        saved = buildConfig();
      }

      // Load custom models
      try {
        custom_models = await api.getCustomModels();
      } catch (_) {
        custom_models = { anthropic: [], openai: [], openrouter: [], ollama: [] };
      }

      // Refresh the pyannoteAI key status — never reveals the value, only
      // whether it's present and a sanitized preview.
      try {
        diarization_pyannote_ai_key_status = await api.getSecret(diarization_pyannote_ai_api_key_env);
      } catch (_) {
        diarization_pyannote_ai_key_status = { is_set: false, preview: null };
      }

      try {
        security_api_key_status = await api.getSecret('MM_API_KEY');
      } catch (_) {
        security_api_key_status = { is_set: false, preview: null };
      }

      // Load dynamic model list for current provider
      loadProviderModels(llm_provider);
      if (llm_fallback_provider) {
        loadFallbackProviderModels(llm_fallback_provider);
      }

      // Load hardware info and transcription engines
      loadHardwareInfo();
      loadTranscriptionEngines();

      // Load backup list
      try {
        backups = await api.getBackups();
      } catch (_) {
        backups = [];
      }
      await loadOffsiteStatus();

      // Load retention status
      try {
        retention_status = await api.getRetentionStatus();
      } catch (_) {
        retention_status = null;
      }

      if (devices.status === 'fulfilled') {
        audioDevices = devices.value.devices || devices.value || [];
      }
    } catch (e) {
      console.error('Failed to load config:', e);
      loadError = e.message || 'Unknown error';
    } finally {
      loading = false;
    }
  }

  /** What the form holds now, in the shape of config.yaml. */
  function buildConfig() {
    const lines = (text) => text.split('\n').map(s => s.trim()).filter(Boolean);
    return {
      user: {
        person_id: user_person_id,
        name: user_name,
        role: user_role
      },
      data_dir: storage_data_dir,
      log_level: log_level,
      recording: {
        audio_device: recording_device,
        sample_rate: recording_sample_rate,
        stop_after_silence_minutes: recording_silence_minutes
      },
      transcription: {
        primary_engine: transcription_engine,
        whisper_model: transcription_model,
        language: 'auto',
        custom_vocabulary: transcription_custom_vocabulary.trim() || null
      },
      diarization: {
        enabled: diarization_enabled,
        engine: diarization_engine,
        model: diarization_model,
        fallback_to_local: diarization_fallback_to_local,
        pyannote_ai: {
          tier: diarization_pyannote_ai_tier,
          api_key_env: diarization_pyannote_ai_api_key_env
        },
        pyannote_mlx: {
          embedding_model: diarization_pyannote_mlx_embedding_model
        }
      },
      generation: {
        llm: {
          primary_provider: llm_provider,
          model: llm_model,
          fallback_provider: llm_fallback_provider || null,
          fallback_model: llm_fallback_model.trim() || null,
          fallback_temperature: llm_fallback_temperature,
          fallback_max_output_tokens: llm_fallback_max_tokens,
          fallback_retry_attempts: llm_fallback_retry_attempts,
          fallback_timeout_seconds: llm_fallback_timeout_seconds,
          temperature: llm_temperature,
          max_output_tokens: llm_max_tokens,
          retry_attempts: llm_retry_attempts,
          timeout_seconds: llm_timeout_seconds,
          ollama: {
            base_url: llm_ollama_base_url,
            timeout_seconds: llm_ollama_timeout_seconds
          },
          openai_compatible: {
            base_url: llm_oai_compat_base_url,
            api_key_env: llm_oai_compat_api_key_env.trim() || null,
            timeout_seconds: llm_oai_compat_timeout_seconds
          }
        },
        templates_dir: gen_templates_dir,
        vendors: lines(gen_vendors_text),
        length_mode: gen_length_mode,
        generate_email_draft: gen_generate_email_draft,
        confidentiality_default: gen_confidentiality_default,
        close_acknowledged_actions: gen_close_acknowledged_actions,
        prior_actions_lookback_meetings: gen_prior_actions_lookback
      },
      brief: {
        summarize_with_llm: brief_summarize_with_llm
      },
      pipeline: {
        mode: pipeline_mode
      },
      storage: {
        sqlite_path: storage_db_path
      },
      backup: {
        enabled: backup_enabled,
        backup_dir: backup_dir,
        interval_hours: backup_interval,
        offsite_dir: backup_offsite_dir.trim(),
        offsite_include_audio: backup_offsite_audio
      },
      export: {
        default_out_dir: export_default_out_dir
      },
      obsidian: {
        enabled: obsidian_enabled,
        vault_path: obsidian_vault_path
      },
      notifications: {
        enabled: notifications_enabled,
        sound: notifications_sound,
        click_url_base: notifications_click_url_base
      },
      api: {
        host: api_host,
        port: api_port,
        cors_origins: lines(api_cors_text)
      },
      security: {
        encryption_enabled: security_encryption_enabled
      },
      mcp: {
        read_only: security_mcp_read_only
      },
      retention: {
        audio_days: retention_audio_days,
        transcript_days: retention_transcript_days,
        minutes_days: retention_minutes_days,
        backup_days: retention_backup_days
      },
      performance: {
        pytorch_mps_fallback: perf_pytorch_mps_fallback
      },
      disk: {
        default_planned_minutes: disk_default_planned_minutes,
        flac_compression_factor: disk_flac_compression_factor,
        watchdog_interval_seconds: disk_watchdog_interval_seconds,
        watchdog_graceful_stop_factor: disk_watchdog_graceful_stop_factor
      }
    };
  }

  // The settings as they were loaded or last saved. Saving sends only the
  // parts that differ, so it can't touch anything else.
  let saved = $state.raw(null);
  const changes = $derived.by(() => {
    if (!saved) return {};
    return Object.fromEntries(
      Object.entries(buildConfig()).filter(([key, value]) => JSON.stringify(value) !== JSON.stringify(saved[key]))
    );
  });
  const dirty = $derived(Object.keys(changes).length > 0);

  async function saveConfig() {
    // Checked here for a quick answer; the server checks again.
    const pathError = storage_db_path_error
      ? `Database path: ${storage_db_path_error}`
      : storage_data_dir_error && `Data directory: ${storage_data_dir_error}`;
    if (pathError) {
      showSection('storage');
      addToast(pathError, 'error');
      return;
    }

    saving = true;
    try {
      const sent = { ...saved, ...changes };
      await api.updateConfig(changes);
      saved = sent;
      addToast('Settings saved', 'success');
      // Refresh the resolved-path hints under the storage inputs so the user
      // immediately sees what their new ~/... value expands to on disk.
      try {
        const rp = await api.getResolvedPaths();
        storage_db_path_resolved = rp?.storage?.sqlite_path?.resolved || '';
        storage_data_dir_resolved = rp?.data_dir?.resolved || '';
        storage_db_path_is_relative = !!rp?.storage?.sqlite_path?.is_relative;
      } catch (_e) {
        // non-fatal
      }
      await loadOffsiteStatus();
    } catch (e) {
      addToast(`Failed to save settings: ${e.message}`, 'error');
    } finally {
      saving = false;
    }
  }

  async function reloadConfig() {
    await loadConfig();
    if (!loadError) addToast('Reloaded from config.yaml', 'info');
  }

  // Ask before leaving with unsaved changes. Never when a recording is about
  // to start: that can't wait.
  let leaveOpen = $state(false);
  let leavingTo = null;
  beforeNavigate(({ cancel, to, type }) => {
    if (!dirty || $recording.startRequested || to?.url.pathname === $page.url.pathname) return;
    if (leavingTo && to?.url.href === leavingTo) return;
    cancel(); // closing the tab: the browser asks
    if (type === 'leave' || !to) return;
    leavingTo = to.url.href;
    leaveOpen = true;
  });

  async function savePyannoteApiKey() {
    if (!diarization_pyannote_ai_api_key_input.trim()) return;
    saving_pyannote_key = true;
    try {
      const result = await api.setSecret(
        diarization_pyannote_ai_api_key_env,
        diarization_pyannote_ai_api_key_input.trim(),
      );
      diarization_pyannote_ai_api_key_input = '';
      diarization_pyannote_ai_key_status = await api.getSecret(diarization_pyannote_ai_api_key_env);
      const restartNote = result?.restart_required ? ' Restart the server to apply.' : '';
      addToast(`API key saved.${restartNote}`, 'success');
    } catch (e) {
      addToast(`Failed to save API key: ${e.message}`, 'error');
    } finally {
      saving_pyannote_key = false;
    }
  }

  async function clearPyannoteApiKey() {
    saving_pyannote_key = true;
    try {
      await api.clearSecret(diarization_pyannote_ai_api_key_env);
      diarization_pyannote_ai_key_status = { is_set: false, preview: null };
      addToast('API key removed. Restart the server to apply.', 'info');
    } catch (e) {
      addToast(`Failed to clear API key: ${e.message}`, 'error');
    } finally {
      saving_pyannote_key = false;
    }
  }

  async function saveApiKey() {
    if (!security_api_key_input.trim()) return;
    saving_api_key = true;
    try {
      const key = security_api_key_input.trim();
      const result = await api.setSecret('MM_API_KEY', key);
      // Store in localStorage so the UI keeps working after server restart
      setStoredApiKey(key);
      security_api_key_input = '';
      security_api_key_status = await api.getSecret('MM_API_KEY');
      addToast('API key saved and activated in this browser. Restart the server to enforce.', 'success');
    } catch (e) {
      addToast(`Failed to save API key: ${e.message}`, 'error');
    } finally {
      saving_api_key = false;
    }
  }

  async function saveEncryptionKey() {
    const key = security_encryption_key_input.trim();
    if (!key) return;
    saving_encryption_key = true;
    try {
      await api.setSecret('MM_ENCRYPTION_KEY', key);
      security_encryption_key_input = '';
      security_encryption_key_visible = false;
      security_encryption_key_set = true;
      addToast('Encryption key saved', 'success');
    } catch (e) {
      addToast(`Failed to save encryption key: ${e.message}`, 'error');
    } finally {
      saving_encryption_key = false;
    }
  }

  async function clearApiKey() {
    saving_api_key = true;
    try {
      await api.clearSecret('MM_API_KEY');
      setStoredApiKey('');
      security_api_key_status = { is_set: false, preview: null };
      addToast('API key removed. Restart the server to apply.', 'info');
    } catch (e) {
      addToast(`Failed to clear API key: ${e.message}`, 'error');
    } finally {
      saving_api_key = false;
    }
  }

  onMount(loadConfig);
</script>

<PageHeader title="Settings">
  {#if !loading && !loadError}
    <button
      onclick={reloadConfig}
      disabled={saving}
      title="Read config.yaml again, with changes made outside this page"
      class="px-2.5 h-[30px] text-[0.8125rem] font-medium rounded-lg border border-[var(--border-subtle)] text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)] hover:text-[var(--text-primary)] disabled:opacity-50"
    >
      Reload from file
    </button>
  {/if}
</PageHeader>

<div class="max-w-5xl mx-auto">

  {#if loading}
    <div class="space-y-6">
      {#each Array(5) as _}
        <Skeleton type="text" lines={3} />
      {/each}
    </div>
  {:else if loadError}
    <LoadError what="your settings" message={loadError} onRetry={loadConfig} />
  {:else}
    <div class="flex items-start gap-10">
    <nav aria-label="Settings" class="sticky top-0 w-44 shrink-0 space-y-0.5">
      {#each SECTIONS as s}
        <a
          href="?section={s.key}"
          data-sveltekit-replacestate
          aria-current={section === s.key ? 'page' : undefined}
          class="block px-3 py-2 rounded-lg text-sm transition-colors duration-150
                 {section === s.key
                   ? 'bg-[var(--bg-surface-hover)] text-[var(--text-primary)] font-medium'
                   : 'text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)] hover:text-[var(--text-primary)]'}"
        >{s.label}</a>
      {/each}
    </nav>
    <div class="flex-1 min-w-0 max-w-2xl">
    <div class="space-y-10">

      <!-- Your Identity -->
      <section hidden={section !== 'general'}>
        <h2 class="text-lg font-semibold text-[var(--text-primary)] mb-1">Your Identity</h2>
        <p class="text-sm text-[var(--text-muted)] mb-4">Who you are — used in meeting minutes prompts, 1:1 copilot, and to identify your actions.</p>

        <div class="space-y-4">
          <div>
            <label for="user-person-id" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Link to Person</label>
            <select id="user-person-id"
              bind:value={user_person_id}
              onchange={(e) => {
                const sel = people_list.find(p => p.person_id === e.target.value);
                if (sel) user_name = sel.name;
              }}
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]"
            >
              <option value="">— Manual (type name below) —</option>
              {#each people_list as person}
                <option value={person.person_id}>{person.name}</option>
              {/each}
            </select>
            <p class="text-xs text-[var(--text-muted)] mt-1">Optional — link your identity to a person already in the database. Name auto-fills on selection.</p>
          </div>
          <div>
            <label for="user-name" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Your Name</label>
            <input id="user-name"
              type="text"
              bind:value={user_name}
              placeholder="e.g. Jurgen"
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]"
            />
          </div>
          <div>
            <label for="user-role" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Your Role</label>
            <input id="user-role"
              type="text"
              bind:value={user_role}
              placeholder="e.g. Engineering Manager"
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]"
            />
            <p class="text-xs text-[var(--text-muted)] mt-1">Adds perspective to meeting minutes (e.g. 1:1 with your manager vs. your direct report).</p>
          </div>
        </div>
      </section>

      <!-- Recording -->
      <section hidden={section !== 'recording'}>
        <h2 class="text-lg font-semibold text-[var(--text-primary)] mb-1">Recording</h2>
        <p class="text-sm text-[var(--text-muted)] mb-4">Configure audio capture settings.</p>

        <div class="space-y-4">
          <div>
            <label for="recording-device" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Audio Device</label>
            <select id="recording-device"
              bind:value={recording_device}
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                     focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
            >
              <option value="auto">Choose automatically</option>
              {#if recording_device !== 'auto' && !audioDevices.some(d => (d.name || d) === recording_device)}
                <option value={recording_device}>{recording_device}{audioDevices.length ? ' (not connected)' : ''}</option>
              {/if}
              {#each audioDevices as device}
                <option value={device.name || device}>{device.name || device}</option>
              {/each}
            </select>
          </div>

          <div>
            <label for="recording-sample-rate" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Sample Rate</label>
            <select id="recording-sample-rate"
              bind:value={recording_sample_rate}
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                     focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
            >
              <option value={16000}>16,000 Hz</option>
              <option value={44100}>44,100 Hz</option>
              <option value={48000}>48,000 Hz</option>
            </select>
          </div>

          <div>
            <label for="recording-silence-minutes" class="block text-sm font-medium text-[var(--text-primary)] mb-1">
              Auto-stop after silence: {recording_silence_minutes === 0 ? 'never' : `${recording_silence_minutes} min`}
            </label>
            <input id="recording-silence-minutes"
              type="range"
              bind:value={recording_silence_minutes}
              min="0" max="60" step="5"
              class="w-full accent-[var(--accent)]"
            />
            <p class="text-xs text-[var(--text-muted)] mt-1">Stops and processes the recording after this much silence. You get a warning 2 minutes before. 0 = never.</p>
          </div>
        </div>
      </section>

      <!-- Transcription -->
      <section hidden={section !== 'recording'}>
        <h2 class="text-lg font-semibold text-[var(--text-primary)] mb-1">Transcription</h2>
        <p class="text-sm text-[var(--text-muted)] mb-4">Configure local speech-to-text engine.</p>

        <div class="space-y-4">
          <div>
            <label for="transcription-engine" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Engine</label>
            <select id="transcription-engine"
              bind:value={transcription_engine}
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                     focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
            >
              <option value="whisper">Faster Whisper (CTranslate2) — GPU-accelerated, best accuracy</option>
              <option value="whisper-cpp">Whisper.cpp (GGML) — faster on CPU, lower memory</option>
            </select>
            {#if transcription_engines.length > 0}
              <div class="mt-1 flex flex-wrap gap-2">
                {#each transcription_engines as eng}
                  <span class="inline-flex items-center gap-1 text-xs px-2 py-0.5 rounded-full
                    {eng.status === 'installed' ? 'bg-green-100 text-[var(--success-text)] dark:bg-green-900/30 dark:text-green-400' : 'bg-yellow-100 text-[var(--warning-text)] dark:bg-yellow-900/30 dark:text-yellow-400'}">
                    <span class="w-1.5 h-1.5 rounded-full {eng.status === 'installed' ? 'bg-green-500' : 'bg-yellow-500'}"></span>
                    {eng.name}: {eng.status === 'installed' ? 'installed' : 'not installed'}
                  </span>
                {/each}
              </div>
            {/if}
          </div>

          <div>
            <label for="transcription-model" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Whisper Model</label>
            <select id="transcription-model"
              bind:value={transcription_model}
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                     focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
            >
              <optgroup label="Standard Models">
                <option value="tiny">tiny (fastest, least accurate)</option>
                <option value="base">base (fast, okay accuracy)</option>
                <option value="small">small (balanced)</option>
                <option value="medium">medium (recommended)</option>
                <option value="large-v3">large-v3 (best accuracy, ~10GB RAM)</option>
              </optgroup>
              <optgroup label="Distil-Whisper (English only, 5-6x faster)">
                <option value="distil-small.en">distil-small.en (English, very fast)</option>
                <option value="distil-medium.en">distil-medium.en (English, fast + accurate)</option>
                <option value="distil-large-v3">distil-large-v3 (English only, fast + accurate)</option>
              </optgroup>
            </select>
            {#if hardware_info?.recommendations?.whisper_model}
              <p class="text-xs text-[var(--text-muted)] mt-1">
                Recommended for your hardware: <strong>{hardware_info.recommendations.whisper_model}</strong>
                ({hardware_info.recommendations.whisper_device} / {hardware_info.recommendations.whisper_compute_type})
              </p>
            {:else}
              <p class="text-xs text-[var(--text-muted)] mt-1">
                Distil models are 5-6x faster but English-only. GPU acceleration is auto-detected.
              </p>
            {/if}
            <p class="text-xs text-[var(--text-muted)] mt-1">
              The spoken language is chosen per meeting on the Record page. For a meeting in any language other than English, English-only models are swapped for large-v3 automatically.
            </p>
          </div>

          <div>
            <label for="transcription-custom-vocabulary" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Custom Vocabulary File</label>
            <input id="transcription-custom-vocabulary"
              type="text"
              bind:value={transcription_custom_vocabulary}
              placeholder="(optional) path/to/vocabulary.txt"
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)] font-mono
                     focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
            />
            <p class="text-xs text-[var(--text-muted)] mt-1">Newline-separated custom terms (company names, jargon, acronyms). Leave blank to disable.</p>
          </div>
        </div>
      </section>

      <!-- Speaker ID -->
      <section hidden={section !== 'recording'}>
        <h2 class="text-lg font-semibold text-[var(--text-primary)] mb-1">Speaker Identification</h2>
        <p class="text-sm text-[var(--text-muted)] mb-4">Speaker diarization settings.</p>

        <div class="space-y-4">
          <label class="flex items-center gap-3 cursor-pointer">
            <input
              type="checkbox"
              bind:checked={diarization_enabled}
              class="w-4 h-4 rounded border-[var(--border-subtle)] text-[var(--accent)]
                     focus:ring-[var(--ring)] focus:ring-2"
            />
            <div>
              <span class="text-sm font-medium text-[var(--text-primary)]">Enable diarization</span>
              <p class="text-xs text-[var(--text-muted)]">Identify and label individual speakers in the transcript.</p>
            </div>
          </label>

          {#if diarization_enabled}
            <div>
              <label for="diariz-engine" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Backend</label>
              <select
                id="diariz-engine"
                bind:value={diarization_engine}
                class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                       focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
              >
                <option value="pyannote">Local — pyannote (PyTorch, default)</option>
                <option value="pyannote-ai">Cloud — pyannoteAI hosted API (paid)</option>
                <option value="pyannote-mlx">Local — pyannote-mlx (Apple Silicon, experimental)</option>
              </select>
              <p class="text-xs text-[var(--text-muted)] mt-1">
                {#if diarization_engine === 'pyannote'}
                  Runs in-process via PyTorch. Free, private. Slow on long meetings (~0.5–1× realtime).
                {:else if diarization_engine === 'pyannote-ai'}
                  Hosted API by the pyannote.audio authors. Fast (minutes), best DER. Paid (€0.04–€0.11/hr). Requires <code class="text-xs">pip install -e '.[diarize-cloud]'</code>.
                {:else if diarization_engine === 'pyannote-mlx'}
                  Apple Silicon hybrid: pyannote segmentation + MLX embedding. Requires <code class="text-xs">pip install -e '.[diarize-mlx]'</code>.
                {/if}
              </p>
              {#if diarization_engine === 'pyannote-mlx'}
                <div class="mt-2 px-3 py-2 rounded border border-amber-500/40 bg-amber-500/10 text-xs text-[var(--text-primary)]">
                  <strong>Experimental — currently no speedup vs <code>pyannote</code> on the <code>community-1</code> model.</strong>
                  In measured runs MLX matches local PyTorch within 3% because the per-utterance fbank step (Python loop) dominates each batch. The wrapper is correct (matching speaker counts and segments) but not yet faster. Planned fix: vectorize the fbank step. For speed today, use <code>pyannote-ai</code>.
                </div>
              {/if}
            </div>

            {#if diarization_engine === 'pyannote' || diarization_engine === 'pyannote-mlx'}
              <div>
                <label for="diariz-model" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Local model</label>
                <input
                  id="diariz-model"
                  type="text"
                  bind:value={diarization_model}
                  class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)] font-mono
                         focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                />
                <p class="text-xs text-[var(--text-muted)] mt-1">HuggingFace model name. Default: <code class="text-xs">pyannote/speaker-diarization-community-1</code> (open weights, CC-BY-4.0). Override to <code class="text-xs">pyannote/speaker-diarization-3.1</code> for the legacy model.</p>
              </div>
            {/if}

            {#if diarization_engine === 'pyannote-ai'}
              <div class="border border-[var(--border-subtle)] rounded-lg p-4 space-y-4 bg-[var(--bg-surface)]">
                <div>
                  <label for="diariz-tier" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Tier</label>
                  <select
                    id="diariz-tier"
                    bind:value={diarization_pyannote_ai_tier}
                    class="w-full px-3 py-2 bg-[var(--bg-primary)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                           focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                  >
                    <option value="community-1">community-1 (~€0.04/hr, open weights)</option>
                    <option value="precision-2">precision-2 (~€0.11/hr, best DER)</option>
                  </select>
                </div>

                <div>
                  <label for="diariz-key-env" class="block text-sm font-medium text-[var(--text-primary)] mb-1">API key env var</label>
                  <input
                    id="diariz-key-env"
                    type="text"
                    bind:value={diarization_pyannote_ai_api_key_env}
                    class="w-full px-3 py-2 bg-[var(--bg-primary)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)] font-mono
                           focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                  />
                  <p class="text-xs text-[var(--text-muted)] mt-1">Name of the environment variable holding the key. Default: <code class="text-xs">PYANNOTEAI_API_KEY</code>.</p>
                </div>

                <div>
                  <label for="diariz-key" class="block text-sm font-medium text-[var(--text-primary)] mb-1">API key</label>
                  {#if diarization_pyannote_ai_key_status.is_set}
                    <div class="flex items-center gap-2 mb-2">
                      <span class="text-xs px-2 py-1 rounded bg-[color-mix(in_srgb,var(--accent)_15%,transparent)] text-[var(--accent)] font-mono">
                        ✓ {diarization_pyannote_ai_key_status.preview ?? 'set'}
                      </span>
                      <button
                        type="button"
                        onclick={clearPyannoteApiKey}
                        disabled={saving_pyannote_key}
                        class="text-xs px-2 py-1 rounded border border-[var(--border-subtle)] text-[var(--text-muted)] hover:text-[var(--text-primary)] disabled:opacity-50"
                      >Remove</button>
                    </div>
                  {/if}
                  <div class="flex gap-2">
                    <input
                      id="diariz-key"
                      type="password"
                      bind:value={diarization_pyannote_ai_api_key_input}
                      placeholder={diarization_pyannote_ai_key_status.is_set ? 'Replace key…' : 'Paste your pyannoteAI API key'}
                      autocomplete="off"
                      class="flex-1 px-3 py-2 bg-[var(--bg-primary)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)] font-mono
                             focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                    />
                    <button
                      type="button"
                      onclick={savePyannoteApiKey}
                      disabled={saving_pyannote_key || !diarization_pyannote_ai_api_key_input.trim()}
                      class="px-3 py-2 bg-fill text-on-fill rounded-lg text-sm font-medium disabled:opacity-50"
                    >{saving_pyannote_key ? 'Saving…' : 'Save key'}</button>
                  </div>
                  <p class="text-xs text-[var(--text-muted)] mt-1">Stored in <code class="text-xs">.env</code> (gitignored, file mode 600). Server restart required to take effect. Get a key at <a href="https://dashboard.pyannote.ai" target="_blank" rel="noopener" class="text-[var(--accent)] hover:underline">dashboard.pyannote.ai</a>.</p>
                </div>

                <label class="flex items-start gap-3 cursor-pointer">
                  <input
                    type="checkbox"
                    bind:checked={diarization_fallback_to_local}
                    class="mt-0.5 w-4 h-4 rounded border-[var(--border-subtle)] text-[var(--accent)]
                           focus:ring-[var(--ring)] focus:ring-2"
                  />
                  <div>
                    <span class="text-sm font-medium text-[var(--text-primary)]">Fall back to local pyannote on cloud failure</span>
                    <p class="text-xs text-[var(--text-muted)]">
                      When the cloud call fails — no internet, expired key, API 5xx, timeout, malformed response — automatically run the local PyTorch pipeline so the meeting still gets diarized. Slower (50 min for a 60-min meeting) but it always works. Disable to surface failures explicitly.
                    </p>
                  </div>
                </label>
              </div>
            {/if}

            {#if diarization_engine === 'pyannote-mlx'}
              <div>
                <label for="diariz-mlx-model" class="block text-sm font-medium text-[var(--text-primary)] mb-1">MLX embedding model</label>
                <input
                  id="diariz-mlx-model"
                  type="text"
                  bind:value={diarization_pyannote_mlx_embedding_model}
                  class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)] font-mono
                         focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                />
                <p class="text-xs text-[var(--text-muted)] mt-1">MLX wespeaker port from the mlx-community HuggingFace org. Replaces only the embedding stage; segmentation and clustering still run on PyTorch.</p>
              </div>
            {/if}
          {/if}
        </div>
      </section>

      <!-- Performance & Hardware -->
      <section hidden={section !== 'recording'}>
        <h2 class="text-lg font-semibold text-[var(--text-primary)] mb-1">Performance & Hardware</h2>
        <p class="text-sm text-[var(--text-muted)] mb-4">Hardware acceleration tuning (applied at service startup).</p>

        <label class="flex items-start gap-3 cursor-pointer">
          <input
            type="checkbox"
            bind:checked={perf_pytorch_mps_fallback}
            class="mt-0.5 w-4 h-4 rounded border-[var(--border-subtle)] text-[var(--accent)]
                   focus:ring-[var(--ring)] focus:ring-2"
          />
          <div>
            <span class="text-sm font-medium text-[var(--text-primary)]">Enable MPS CPU fallback (Apple Silicon)</span>
            <p class="text-xs text-[var(--text-muted)] mt-0.5">
              Sets <code class="text-xs bg-[var(--bg-surface)] px-1 py-0.5 rounded">PYTORCH_ENABLE_MPS_FALLBACK=1</code>.
              When Metal GPU doesn't support an operation, quietly fall back to CPU instead of crashing.
              Recommended on Apple Silicon — ~5–10× faster diarization than pure CPU. No effect on Intel/NVIDIA hardware.
            </p>
            <p class="text-xs text-[var(--warning-text)] mt-1">
              Requires service restart (<code class="text-xs">mm service stop &amp;&amp; mm service start</code>) to take effect.
            </p>
          </div>
        </label>
      </section>

      <!-- Minutes Generation -->
      <section hidden={section !== 'ai'}>
        <h2 class="text-lg font-semibold text-[var(--text-primary)] mb-1">Minutes Generation</h2>
        <p class="text-sm text-[var(--text-muted)] mb-4">LLM configuration for generating meeting minutes.</p>

        <div class="space-y-4">
          <div>
            <label for="llm-provider" class="block text-sm font-medium text-[var(--text-primary)] mb-1">LLM Provider</label>
            <select id="llm-provider"
              bind:value={llm_provider}
              onchange={() => {
                const defaults = {
                  anthropic: 'claude-sonnet-4-6',
                  openai: 'gpt-4o',
                  openrouter: 'anthropic/claude-sonnet-4',
                  ollama: 'llama3',
                  openai_compatible: ''
                };
                llm_model = defaults[llm_provider] || '';
                llm_custom_model = '';
                loadProviderModels(llm_provider);
              }}
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                     focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
            >
              <option value="anthropic">Anthropic</option>
              <option value="openai">OpenAI</option>
              <option value="openrouter">OpenRouter</option>
              <option value="ollama">Ollama (local)</option>
              <option value="openai_compatible">OpenAI Compatible Local (LM Studio, vLLM, …)</option>
            </select>
            {#if llm_provider === 'openrouter'}
              <p class="text-xs text-[var(--text-muted)] mt-1">Access 200+ models from multiple providers via OpenRouter.</p>
            {:else if llm_provider === 'openai_compatible'}
              <p class="text-xs text-[var(--text-muted)] mt-1">Any local server speaking the OpenAI chat-completions API — LM Studio, vLLM, llama.cpp, text-generation-webui, etc.</p>
            {/if}
          </div>

          <div>
            <div class="flex items-center justify-between mb-1">
              <label class="block text-sm font-medium text-[var(--text-primary)]">Model</label>
              <button
                onclick={() => loadProviderModels(llm_provider, true)}
                disabled={models_loading}
                class="flex items-center gap-1 px-2 py-1 text-xs text-[var(--text-muted)] hover:text-[var(--text-primary)]
                       transition-colors duration-150 disabled:opacity-50"
                title={llm_provider === 'ollama' ? 'Refresh models from local Ollama' : 'Refresh model list from provider API'}
              >
                <svg class="w-3.5 h-3.5 {models_loading ? 'animate-spin' : ''}" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2">
                  <path stroke-linecap="round" stroke-linejoin="round" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
                </svg>
                {models_loading ? 'Loading...' : 'Refresh'}
              </button>
            </div>

            {#if models_loading}
              <select aria-label="Model"
                disabled
                class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-muted)]
                       focus:outline-none opacity-60"
              >
                <option>Loading models from {llm_provider}...</option>
              </select>
            {:else if llm_provider === 'ollama'}
              <!-- Ollama: models fetched from local Ollama instance -->
              {#if provider_models.length > 0}
                <select aria-label="Model"
                  bind:value={llm_model}
                  class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                         focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                >
                  {#each provider_models as m}
                    <option value={m.id}>
                      {m.name}{m.parameter_size ? ` (${m.parameter_size})` : ''}{m.size_gb ? ` — ${m.size_gb}GB` : ''}
                    </option>
                  {/each}
                  {#if custom_models.ollama?.length > 0}
                    <optgroup label="Previously used">
                      {#each custom_models.ollama as m}
                        {#if !provider_models.some(pm => pm.id === m)}
                          <option value={m}>{m}</option>
                        {/if}
                      {/each}
                    </optgroup>
                  {/if}
                </select>
              {:else}
                <select aria-label="Model"
                  bind:value={llm_model}
                  class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                         focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                >
                  {#if custom_models.ollama?.length > 0}
                    {#each custom_models.ollama as m}
                      <option value={m}>{m}</option>
                    {/each}
                  {:else}
                    <option value="" disabled>No models found — is Ollama running?</option>
                  {/if}
                </select>
              {/if}
              {#if hardware_info?.ollama}
                <div class="mt-1 flex items-center gap-2">
                  <span class="inline-flex items-center gap-1 text-xs px-2 py-0.5 rounded-full
                    {hardware_info.ollama.running ? 'bg-green-100 text-[var(--success-text)] dark:bg-green-900/30 dark:text-green-400' : 'bg-red-100 text-[var(--danger-text)] dark:bg-red-900/30 dark:text-red-400'}">
                    <span class="w-1.5 h-1.5 rounded-full {hardware_info.ollama.running ? 'bg-green-500' : 'bg-red-500'}"></span>
                    Ollama: {hardware_info.ollama.running ? `running (v${hardware_info.ollama.version})` : hardware_info.ollama.installed ? 'installed but not running' : 'not installed'}
                  </span>
                </div>
              {/if}
              {#if hardware_info?.recommendations?.ollama_models?.length > 0}
                <p class="text-xs text-[var(--text-muted)] mt-1">
                  Recommended for your hardware: {hardware_info.recommendations.ollama_models.slice(0, 3).join(', ')}
                </p>
              {/if}
            {:else if provider_models.length > 0 && llm_provider === 'openrouter'}
              <!-- OpenRouter: grouped by provider with pricing -->
              <select aria-label="Model"
                bind:value={llm_model}
                class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                       focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
              >
                {#each groupModelsByProvider(provider_models) as [group, models]}
                  <optgroup label={group}>
                    {#each models as m}
                      <option value={m.id}>{formatModelLabel(m)}</option>
                    {/each}
                  </optgroup>
                {/each}
                {#if custom_models.openrouter?.length > 0}
                  <optgroup label="Previously used (custom)">
                    {#each custom_models.openrouter as m}
                      {#if !provider_models.some(pm => pm.id === m)}
                        <option value={m}>{m}</option>
                      {/if}
                    {/each}
                  </optgroup>
                {/if}
              </select>
            {:else if provider_models.length > 0}
              <!-- Anthropic / OpenAI: flat list from API -->
              <select aria-label="Model"
                bind:value={llm_model}
                class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                       focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
              >
                {#each provider_models as m}
                  <option value={m.id}>{formatModelLabel(m)}</option>
                {/each}
                {#if custom_models[llm_provider]?.length > 0}
                  <optgroup label="Previously used (custom)">
                    {#each custom_models[llm_provider] as m}
                      {#if !provider_models.some(pm => pm.id === m)}
                        <option value={m}>{m}</option>
                      {/if}
                    {/each}
                  </optgroup>
                {/if}
              </select>
            {:else}
              <!-- Fallback: empty state -->
              <select aria-label="Model"
                bind:value={llm_model}
                class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                       focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
              >
                {#if llm_model}
                  <option value={llm_model}>{llm_model}</option>
                {/if}
                <option value="" disabled>Could not load models — enter one below</option>
              </select>
            {/if}

            {#if models_warning}
              <p class="text-xs text-[var(--warning-text)] mt-1">{models_warning}</p>
            {/if}
            {#if models_source === 'cache' || models_source === 'stale_cache'}
              <p class="text-xs text-[var(--text-muted)] mt-1">Showing cached models. Click Refresh to update.</p>
            {/if}

            <!-- Custom model input for all providers -->
            <div class="mt-2">
              <div class="flex gap-2">
                <input aria-label="Custom model ID"
                  type="text"
                  bind:value={llm_custom_model}
                  placeholder={llm_provider === 'openrouter' ? 'e.g., anthropic/claude-opus-4' : llm_provider === 'ollama' ? 'e.g., llama3' : llm_provider === 'openai_compatible' ? 'e.g., qwen2.5-7b-instruct' : `Enter a custom ${llm_provider} model ID`}
                  class="flex-1 px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)] font-mono
                         focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                />
                <button
                  onclick={() => {
                    if (llm_custom_model.trim()) {
                      llm_model = llm_custom_model.trim();
                      llm_custom_model = '';
                    }
                  }}
                  disabled={!llm_custom_model.trim()}
                  class="px-4 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm font-medium text-[var(--text-primary)]
                         hover:bg-[var(--bg-surface-hover)] disabled:opacity-50 transition-colors duration-150 whitespace-nowrap"
                >
                  Use
                </button>
              </div>
              <p class="text-xs text-[var(--text-muted)] mt-1">
                Type a custom model ID and click Use. It will be saved to the dropdown after a successful generation.
              </p>
            </div>

            {#if llm_model}
              <p class="text-xs text-[var(--text-secondary)] mt-2 font-mono">
                Active model: {llm_model}
              </p>
            {/if}
          </div>

          <div>
            <label for="llm-temperature" class="block text-sm font-medium text-[var(--text-primary)] mb-1">
              Temperature: {llm_temperature.toFixed(1)}
            </label>
            <input id="llm-temperature"
              type="range"
              bind:value={llm_temperature}
              min="0" max="1" step="0.1"
              class="w-full accent-[var(--accent)]"
            />
          </div>

          <div>
            <label for="llm-max-tokens" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Max Tokens</label>
            <input id="llm-max-tokens"
              type="number"
              bind:value={llm_max_tokens}
              min="256" max="32768" step="256"
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                     focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
            />
          </div>

          <div class="grid grid-cols-2 gap-3">
            <div>
              <label for="llm-retry-attempts" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Retry Attempts</label>
              <input id="llm-retry-attempts"
                type="number"
                bind:value={llm_retry_attempts}
                min="0" max="10" step="1"
                class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                       focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
              />
            </div>
            <div>
              <label for="llm-timeout-seconds" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Timeout (seconds)</label>
              <input id="llm-timeout-seconds"
                type="number"
                bind:value={llm_timeout_seconds}
                min="10" max="600" step="10"
                class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                       focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
              />
            </div>
          </div>

          <div class="pt-2 border-t border-[var(--border-subtle)]">
            <p class="text-sm font-medium text-[var(--text-primary)] mb-2">Fallback Provider</p>
            <p class="text-xs text-[var(--text-muted)] mb-2">Used if the primary provider fails after all retries. Leave settings blank to inherit from primary.</p>

            <div class="space-y-4">
              <!-- Fallback provider selector -->
              <div>
                <label for="llm-fallback-provider" class="block text-sm font-medium text-[var(--text-primary)] mb-1">LLM Provider</label>
                <select id="llm-fallback-provider"
                  bind:value={llm_fallback_provider}
                  onchange={() => {
                    const defaults = {
                      anthropic: 'claude-sonnet-4-6',
                      openai: 'gpt-4o',
                      openrouter: 'anthropic/claude-sonnet-4',
                      ollama: 'llama3',
                      openai_compatible: ''
                    };
                    llm_fallback_model = llm_fallback_provider ? (defaults[llm_fallback_provider] || '') : '';
                    llm_fallback_custom_model = '';
                    if (llm_fallback_provider) {
                      loadFallbackProviderModels(llm_fallback_provider);
                    } else {
                      fallback_provider_models = [];
                    }
                  }}
                  class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                         focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                >
                  <option value="">Disabled</option>
                  <option value="anthropic">Anthropic</option>
                  <option value="openai">OpenAI</option>
                  <option value="openrouter">OpenRouter</option>
                  <option value="ollama">Ollama (local)</option>
                  <option value="openai_compatible">OpenAI Compatible Local (LM Studio, vLLM, …)</option>
                </select>
              </div>

              {#if llm_fallback_provider}
                <!-- Fallback model selector -->
                <div>
                  <div class="flex items-center justify-between mb-1">
                    <label class="block text-sm font-medium text-[var(--text-primary)]">Model</label>
                    <button
                      onclick={() => loadFallbackProviderModels(llm_fallback_provider, true)}
                      disabled={fallback_models_loading}
                      class="flex items-center gap-1 px-2 py-1 text-xs text-[var(--text-muted)] hover:text-[var(--text-primary)]
                             transition-colors duration-150 disabled:opacity-50"
                      title="Refresh model list from provider API"
                    >
                      <svg class="w-3.5 h-3.5 {fallback_models_loading ? 'animate-spin' : ''}" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2">
                        <path stroke-linecap="round" stroke-linejoin="round" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
                      </svg>
                      {fallback_models_loading ? 'Loading...' : 'Refresh'}
                    </button>
                  </div>

                  {#if fallback_models_loading}
                    <select aria-label="Fallback model"
                      disabled
                      class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-muted)]
                             focus:outline-none opacity-60"
                    >
                      <option>Loading models from {llm_fallback_provider}...</option>
                    </select>
                  {:else if llm_fallback_provider === 'ollama'}
                    {#if fallback_provider_models.length > 0}
                      <select aria-label="Fallback model"
                        bind:value={llm_fallback_model}
                        class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                               focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                      >
                        {#each fallback_provider_models as m}
                          <option value={m.id}>
                            {m.name}{m.parameter_size ? ` (${m.parameter_size})` : ''}{m.size_gb ? ` — ${m.size_gb}GB` : ''}
                          </option>
                        {/each}
                        {#if custom_models.ollama?.length > 0}
                          <optgroup label="Previously used">
                            {#each custom_models.ollama as m}
                              {#if !fallback_provider_models.some(pm => pm.id === m)}
                                <option value={m}>{m}</option>
                              {/if}
                            {/each}
                          </optgroup>
                        {/if}
                      </select>
                    {:else}
                      <select aria-label="Fallback model"
                        bind:value={llm_fallback_model}
                        class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                               focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                      >
                        {#if custom_models.ollama?.length > 0}
                          {#each custom_models.ollama as m}
                            <option value={m}>{m}</option>
                          {/each}
                        {:else}
                          <option value="" disabled>No models found — is Ollama running?</option>
                        {/if}
                      </select>
                    {/if}
                  {:else if fallback_provider_models.length > 0 && llm_fallback_provider === 'openrouter'}
                    <select aria-label="Fallback model"
                      bind:value={llm_fallback_model}
                      class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                             focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                    >
                      {#each groupModelsByProvider(fallback_provider_models) as [group, models]}
                        <optgroup label={group}>
                          {#each models as m}
                            <option value={m.id}>{formatModelLabel(m)}</option>
                          {/each}
                        </optgroup>
                      {/each}
                      {#if custom_models.openrouter?.length > 0}
                        <optgroup label="Previously used (custom)">
                          {#each custom_models.openrouter as m}
                            {#if !fallback_provider_models.some(pm => pm.id === m)}
                              <option value={m}>{m}</option>
                            {/if}
                          {/each}
                        </optgroup>
                      {/if}
                    </select>
                  {:else if fallback_provider_models.length > 0}
                    <select aria-label="Fallback model"
                      bind:value={llm_fallback_model}
                      class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                             focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                    >
                      {#each fallback_provider_models as m}
                        <option value={m.id}>{formatModelLabel(m)}</option>
                      {/each}
                      {#if custom_models[llm_fallback_provider]?.length > 0}
                        <optgroup label="Previously used (custom)">
                          {#each custom_models[llm_fallback_provider] as m}
                            {#if !fallback_provider_models.some(pm => pm.id === m)}
                              <option value={m}>{m}</option>
                            {/if}
                          {/each}
                        </optgroup>
                      {/if}
                    </select>
                  {:else}
                    <select aria-label="Fallback model"
                      bind:value={llm_fallback_model}
                      class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                             focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                    >
                      {#if llm_fallback_model}
                        <option value={llm_fallback_model}>{llm_fallback_model}</option>
                      {/if}
                      <option value="" disabled>Could not load models — enter one below</option>
                    </select>
                  {/if}

                  {#if fallback_models_warning}
                    <p class="text-xs text-[var(--warning-text)] mt-1">{fallback_models_warning}</p>
                  {/if}

                  <div class="mt-2">
                    <div class="flex gap-2">
                      <input aria-label="Custom fallback model ID"
                        type="text"
                        bind:value={llm_fallback_custom_model}
                        placeholder={llm_fallback_provider === 'openrouter' ? 'e.g., anthropic/claude-opus-4' : llm_fallback_provider === 'ollama' ? 'e.g., llama3' : llm_fallback_provider === 'openai_compatible' ? 'e.g., qwen2.5-7b-instruct' : `Enter a custom ${llm_fallback_provider} model ID`}
                        class="flex-1 px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)] font-mono
                               focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                      />
                      <button
                        onclick={() => {
                          if (llm_fallback_custom_model.trim()) {
                            llm_fallback_model = llm_fallback_custom_model.trim();
                            llm_fallback_custom_model = '';
                          }
                        }}
                        disabled={!llm_fallback_custom_model.trim()}
                        class="px-4 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm font-medium text-[var(--text-primary)]
                               hover:bg-[var(--bg-surface-hover)] disabled:opacity-50 transition-colors duration-150 whitespace-nowrap"
                      >
                        Use
                      </button>
                    </div>
                    <p class="text-xs text-[var(--text-muted)] mt-1">
                      Type a custom model ID and click Use.
                    </p>
                  </div>

                  {#if llm_fallback_model}
                    <p class="text-xs text-[var(--text-secondary)] mt-2 font-mono">
                      Active model: {llm_fallback_model}
                    </p>
                  {/if}
                </div>

                <!-- Fallback Temperature -->
                <div>
                  <label for="llm-fallback-temperature" class="block text-sm font-medium text-[var(--text-primary)] mb-1">
                    Temperature: {llm_fallback_temperature !== null ? llm_fallback_temperature.toFixed(1) : `inherit (${llm_temperature.toFixed(1)})`}
                  </label>
                  <div class="flex items-center gap-2">
                    <input id="llm-fallback-temperature"
                      type="range"
                      value={llm_fallback_temperature ?? llm_temperature}
                      oninput={(e) => { llm_fallback_temperature = parseFloat(e.target.value); }}
                      min="0" max="1" step="0.1"
                      class="flex-1 accent-[var(--accent)]"
                    />
                    {#if llm_fallback_temperature !== null}
                      <button
                        onclick={() => { llm_fallback_temperature = null; }}
                        class="text-xs text-[var(--text-muted)] hover:text-[var(--text-primary)] whitespace-nowrap"
                        title="Reset to inherit from primary"
                      >reset</button>
                    {/if}
                  </div>
                </div>

                <!-- Fallback Max Tokens -->
                <div>
                  <label for="llm-fallback-max-tokens" class="block text-sm font-medium text-[var(--text-primary)] mb-1">
                    Max Tokens {llm_fallback_max_tokens === null ? `(inherit: ${llm_max_tokens})` : ''}
                  </label>
                  <div class="flex items-center gap-2">
                    <input id="llm-fallback-max-tokens"
                      type="number"
                      value={llm_fallback_max_tokens ?? llm_max_tokens}
                      oninput={(e) => { llm_fallback_max_tokens = parseInt(e.target.value) || null; }}
                      min="256" max="32768" step="256"
                      class="flex-1 px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                             focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                    />
                    {#if llm_fallback_max_tokens !== null}
                      <button
                        onclick={() => { llm_fallback_max_tokens = null; }}
                        class="text-xs text-[var(--text-muted)] hover:text-[var(--text-primary)] whitespace-nowrap"
                        title="Reset to inherit from primary"
                      >reset</button>
                    {/if}
                  </div>
                </div>

                <!-- Fallback Retry & Timeout -->
                <div class="grid grid-cols-2 gap-3">
                  <div>
                    <label for="llm-fallback-retry-attempts" class="block text-sm font-medium text-[var(--text-primary)] mb-1">
                      Retry Attempts {llm_fallback_retry_attempts === null ? `(inherit: ${llm_retry_attempts})` : ''}
                    </label>
                    <div class="flex items-center gap-2">
                      <input id="llm-fallback-retry-attempts"
                        type="number"
                        value={llm_fallback_retry_attempts ?? llm_retry_attempts}
                        oninput={(e) => { llm_fallback_retry_attempts = parseInt(e.target.value) || null; }}
                        min="0" max="10" step="1"
                        class="flex-1 px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                               focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                      />
                      {#if llm_fallback_retry_attempts !== null}
                        <button
                          onclick={() => { llm_fallback_retry_attempts = null; }}
                          class="text-xs text-[var(--text-muted)] hover:text-[var(--text-primary)] whitespace-nowrap"
                          title="Reset to inherit from primary"
                        >reset</button>
                      {/if}
                    </div>
                  </div>
                  <div>
                    <label for="llm-fallback-timeout-seconds" class="block text-sm font-medium text-[var(--text-primary)] mb-1">
                      Timeout (seconds) {llm_fallback_timeout_seconds === null ? `(inherit: ${llm_timeout_seconds})` : ''}
                    </label>
                    <div class="flex items-center gap-2">
                      <input id="llm-fallback-timeout-seconds"
                        type="number"
                        value={llm_fallback_timeout_seconds ?? llm_timeout_seconds}
                        oninput={(e) => { llm_fallback_timeout_seconds = parseInt(e.target.value) || null; }}
                        min="10" max="600" step="10"
                        class="flex-1 px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                               focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                      />
                      {#if llm_fallback_timeout_seconds !== null}
                        <button
                          onclick={() => { llm_fallback_timeout_seconds = null; }}
                          class="text-xs text-[var(--text-muted)] hover:text-[var(--text-primary)] whitespace-nowrap"
                          title="Reset to inherit from primary"
                        >reset</button>
                      {/if}
                    </div>
                  </div>
                </div>
              {/if}
            </div>
          </div>

          {#if llm_provider === 'ollama' || llm_fallback_provider === 'ollama'}
            <div class="pt-2 border-t border-[var(--border-subtle)]">
              <p class="text-sm font-medium text-[var(--text-primary)] mb-2">Ollama Server</p>
              <div class="grid grid-cols-2 gap-3">
                <div>
                  <label for="llm-ollama-base-url" class="block text-xs text-[var(--text-muted)] mb-1">Base URL</label>
                  <input id="llm-ollama-base-url"
                    type="text"
                    bind:value={llm_ollama_base_url}
                    placeholder="http://localhost:11434"
                    class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)] font-mono
                           focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                  />
                </div>
                <div>
                  <label for="llm-ollama-timeout-seconds" class="block text-xs text-[var(--text-muted)] mb-1">Timeout (seconds)</label>
                  <input id="llm-ollama-timeout-seconds"
                    type="number"
                    bind:value={llm_ollama_timeout_seconds}
                    min="30" max="1800" step="30"
                    class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                           focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                  />
                </div>
              </div>
              <p class="text-xs text-[var(--text-muted)] mt-1">Local models can be slow — give them a generous timeout.</p>
            </div>
          {/if}

          {#if llm_provider === 'openai_compatible' || llm_fallback_provider === 'openai_compatible'}
            <div class="pt-2 border-t border-[var(--border-subtle)]">
              <p class="text-sm font-medium text-[var(--text-primary)] mb-2">OpenAI-Compatible Local Server</p>
              <div class="grid grid-cols-2 gap-3">
                <div>
                  <label for="llm-oai-compat-base-url" class="block text-xs text-[var(--text-muted)] mb-1">Base URL</label>
                  <input id="llm-oai-compat-base-url"
                    type="text"
                    bind:value={llm_oai_compat_base_url}
                    placeholder="http://localhost:1234/v1"
                    class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)] font-mono
                           focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                  />
                </div>
                <div>
                  <label for="llm-oai-compat-timeout-seconds" class="block text-xs text-[var(--text-muted)] mb-1">Timeout (seconds)</label>
                  <input id="llm-oai-compat-timeout-seconds"
                    type="number"
                    bind:value={llm_oai_compat_timeout_seconds}
                    min="30" max="1800" step="30"
                    class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                           focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                  />
                </div>
              </div>
              <div class="mt-3">
                <label for="llm-oai-compat-api-key-env" class="block text-xs text-[var(--text-muted)] mb-1">API key env var <span class="text-[var(--text-muted)]">(optional)</span></label>
                <input id="llm-oai-compat-api-key-env"
                  type="text"
                  bind:value={llm_oai_compat_api_key_env}
                  placeholder="leave empty for unauthenticated local servers"
                  class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)] font-mono
                         focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                />
                <p class="text-xs text-[var(--text-muted)] mt-1">
                  Name of an environment variable holding the API key (e.g. <code class="text-xs bg-[var(--bg-surface)] px-1 py-0.5 rounded">MY_LOCAL_LLM_KEY</code>). The value never lives in YAML. Most local servers don't authenticate — leave empty if yours doesn't.
                </p>
              </div>
              <p class="text-xs text-[var(--text-muted)] mt-2">
                Point at any server speaking the OpenAI chat-completions API. URL should end in <code class="text-xs">/v1</code>. LM Studio: <code class="text-xs">http://localhost:1234/v1</code>. vLLM: <code class="text-xs">http://localhost:8000/v1</code>.
              </p>
            </div>
          {/if}
        </div>
      </section>

      <!-- Minutes Content -->
      <section hidden={section !== 'minutes'}>
        <h2 class="text-lg font-semibold text-[var(--text-primary)] mb-1">Minutes Content</h2>
        <p class="text-sm text-[var(--text-muted)] mb-4">Controls what the generated minutes include and how verbose they are.</p>

        <div class="space-y-4">
          <div>
            <label for="gen-length-mode" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Length Mode</label>
            <select id="gen-length-mode"
              bind:value={gen_length_mode}
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                     focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
            >
              <option value="concise">Concise (~150–400 words, TL;DR-first) — recommended</option>
              <option value="standard">Standard (~400–900 words)</option>
              <option value="verbose">Verbose (~900–1500 words)</option>
            </select>
          </div>

          <div>
            <label for="gen-confidentiality-default" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Default Confidentiality</label>
            <select id="gen-confidentiality-default"
              bind:value={gen_confidentiality_default}
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                     focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
            >
              <option value="auto">Auto (LLM classifies)</option>
              <option value="public">Public</option>
              <option value="internal">Internal</option>
              <option value="confidential">Confidential</option>
              <option value="restricted">Restricted</option>
            </select>
            <p class="text-xs text-[var(--text-muted)] mt-1">Floor for confidentiality labelling on generated minutes.</p>
          </div>

          <label class="flex items-start gap-3 cursor-pointer">
            <input
              type="checkbox"
              bind:checked={gen_generate_email_draft}
              class="mt-0.5 w-4 h-4 rounded border-[var(--border-subtle)] text-[var(--accent)]
                     focus:ring-[var(--ring)] focus:ring-2"
            />
            <div>
              <span class="text-sm font-medium text-[var(--text-primary)]">Generate follow-up email draft</span>
              <p class="text-xs text-[var(--text-muted)]">Emit a ready-to-send email draft section per meeting.</p>
            </div>
          </label>

          <label class="flex items-start gap-3 cursor-pointer">
            <input
              type="checkbox"
              bind:checked={gen_close_acknowledged_actions}
              class="mt-0.5 w-4 h-4 rounded border-[var(--border-subtle)] text-[var(--accent)]
                     focus:ring-[var(--ring)] focus:ring-2"
            />
            <div>
              <span class="text-sm font-medium text-[var(--text-primary)]">Close acknowledged prior actions</span>
              <p class="text-xs text-[var(--text-muted)]">Auto-close open action items from earlier meetings when acknowledged done.</p>
            </div>
          </label>

          <div>
            <label for="gen-prior-actions-lookback" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Prior actions lookback (meetings)</label>
            <input id="gen-prior-actions-lookback"
              type="number"
              bind:value={gen_prior_actions_lookback}
              min="0" max="20" step="1"
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                     focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
            />
            <p class="text-xs text-[var(--text-muted)] mt-1">How many previous meetings to scan for open actions.</p>
          </div>

          <div>
            <label for="gen-vendors-text" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Vendors</label>
            <textarea id="gen-vendors-text"
              bind:value={gen_vendors_text}
              rows="3"
              placeholder="AWS&#10;NetApp"
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)] font-mono
                     focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
            ></textarea>
            <p class="text-xs text-[var(--text-muted)] mt-1">One vendor name per line. Each gets a service-feedback sub-section in the template.</p>
          </div>

          <div>
            <label for="gen-templates-dir" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Templates Directory</label>
            <input id="gen-templates-dir"
              type="text"
              bind:value={gen_templates_dir}
              placeholder="templates"
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)] font-mono
                     focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
            />
            <p class="text-xs text-[var(--text-muted)] mt-1">Directory containing .md.j2 Jinja templates.</p>
          </div>
        </div>
      </section>

      <!-- Briefing -->
      <section hidden={section !== 'minutes'}>
        <h2 class="text-lg font-semibold text-[var(--text-primary)] mb-1">Pre-meeting Briefing</h2>
        <p class="text-sm text-[var(--text-muted)] mb-4">Settings for the per-meeting briefing page.</p>

        <label class="flex items-start gap-3 cursor-pointer">
          <input
            type="checkbox"
            bind:checked={brief_summarize_with_llm}
            class="mt-0.5 w-4 h-4 rounded border-[var(--border-subtle)] text-[var(--accent)]
                   focus:ring-[var(--ring)] focus:ring-2"
          />
          <div>
            <span class="text-sm font-medium text-[var(--text-primary)]">Summarize briefing with LLM</span>
            <p class="text-xs text-[var(--text-muted)]">Run a two-sentence LLM synthesis over the briefing sections. Off by default (DB-only).</p>
          </div>
        </label>
      </section>

      <!-- Pipeline -->
      <section hidden={section !== 'minutes'}>
        <h2 class="text-lg font-semibold text-[var(--text-primary)] mb-1">Pipeline</h2>
        <p class="text-sm text-[var(--text-muted)] mb-4">How recordings are processed.</p>

        <div>
          <label for="pipeline-mode" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Mode</label>
          <select id="pipeline-mode"
            bind:value={pipeline_mode}
            class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                   focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
          >
            <option value="automatic">Automatic (process immediately after recording)</option>
            <option value="semi-automatic">Semi-automatic (ask before processing)</option>
            <option value="manual">Manual (process on demand only)</option>
          </select>
        </div>
      </section>

      <!-- Storage -->
      <section hidden={section !== 'storage'}>
        <h2 class="text-lg font-semibold text-[var(--text-primary)] mb-1">Storage</h2>
        <p class="text-sm text-[var(--text-muted)] mb-4">
          Data storage paths. Use an absolute path (e.g.
          <code>/Users/you/MeetingMinutesTaker/db/meetings.db</code>) or one
          starting with <code>~</code> — relative paths resolve against the
          launching cwd and can silently point at the wrong file.
        </p>

        <div class="space-y-4">
          <div>
            <label for="storage-db-path" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Database Path</label>
            <input id="storage-db-path"
              type="text"
              bind:value={storage_db_path}
              placeholder="~/MeetingMinutesTaker/db/meetings.db"
              aria-invalid={storage_db_path_error ? 'true' : 'false'}
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border rounded-lg text-sm text-[var(--text-primary)] font-mono
                     focus:outline-none focus:ring-2 focus:ring-[var(--ring)]
                     {storage_db_path_error ? 'border-red-500' : 'border-[var(--border-subtle)]'}"
            />
            {#if storage_db_path_error}
              <p class="text-xs text-[var(--danger-text)] mt-1">{storage_db_path_error}</p>
            {:else if storage_db_path_resolved && storage_db_path_resolved !== storage_db_path}
              <p class="text-xs text-[var(--text-muted)] mt-1 font-mono">
                Resolves to: {storage_db_path_resolved}
              </p>
            {/if}
            {#if storage_db_path_is_relative && !storage_db_path_error}
              <p class="text-xs text-[var(--warning-text)] mt-1">
                Saved value is relative — recommend switching to an absolute or
                <code>~</code>-prefixed path before migrating to another machine.
              </p>
            {/if}
          </div>

          <div>
            <label for="storage-data-dir" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Data Directory</label>
            <input id="storage-data-dir"
              type="text"
              bind:value={storage_data_dir}
              placeholder="~/MeetingMinutesTaker/data"
              aria-invalid={storage_data_dir_error ? 'true' : 'false'}
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border rounded-lg text-sm text-[var(--text-primary)] font-mono
                     focus:outline-none focus:ring-2 focus:ring-[var(--ring)]
                     {storage_data_dir_error ? 'border-red-500' : 'border-[var(--border-subtle)]'}"
            />
            {#if storage_data_dir_error}
              <p class="text-xs text-[var(--danger-text)] mt-1">{storage_data_dir_error}</p>
            {:else if storage_data_dir_resolved && storage_data_dir_resolved !== storage_data_dir}
              <p class="text-xs text-[var(--text-muted)] mt-1 font-mono">
                Resolves to: {storage_data_dir_resolved}
              </p>
            {/if}
          </div>
        </div>
      </section>

      <!-- Backup -->
      <section hidden={section !== 'storage'}>
        <h2 class="text-lg font-semibold text-[var(--text-primary)] mb-1">Backups</h2>
        <p class="text-sm text-[var(--text-muted)] mb-4">Database snapshots on this disk, and an optional full copy in a cloud folder.</p>

        <div class="space-y-4">
          <label class="flex items-center gap-3 cursor-pointer">
            <input
              type="checkbox"
              bind:checked={backup_enabled}
              class="w-4 h-4 rounded border-[var(--border-subtle)] text-[var(--accent)]
                     focus:ring-[var(--ring)] focus:ring-2"
            />
            <div>
              <span class="text-sm font-medium text-[var(--text-primary)]">Enable automatic backups</span>
              <p class="text-xs text-[var(--text-muted)]">Back up after each meeting and while the server runs, when something changed.</p>
            </div>
          </label>

          <div>
            <label for="backup-dir" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Backup Directory</label>
            <input id="backup-dir"
              type="text"
              bind:value={backup_dir}
              placeholder="backups"
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)] font-mono
                     focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
            />
          </div>

          <div>
            <label for="backup-offsite-dir" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Cloud Backup Folder</label>
            <input
              id="backup-offsite-dir"
              type="text"
              bind:value={backup_offsite_dir}
              placeholder="~/Library/CloudStorage/OneDrive-Personal/MeetingMinutesBackup"
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)] font-mono
                     focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
            />
            <p class="text-xs text-[var(--text-muted)] mt-1">
              A folder inside OneDrive, Google Drive, iCloud Drive or Dropbox. Each backup also copies the database,
              recordings, transcripts, minutes, notes, attachments, settings and templates there, so a failed disk loses nothing.
              API keys and the encryption key are not copied. Leave empty to turn off.
            </p>
            {#if offsite_status?.configured}
              {#if offsite_status.error}
                <p class="text-xs text-[var(--danger-text)] mt-1">Not available: {offsite_status.error}</p>
              {:else if offsite_status.last_backup}
                <p class="text-xs text-[var(--text-secondary)] mt-1">
                  Last cloud backup: {new Date(offsite_status.last_backup).toLocaleString()}
                  ({offsite_status.meetings} meeting{offsite_status.meetings !== 1 ? 's' : ''})
                </p>
              {:else}
                <p class="text-xs text-[var(--text-secondary)] mt-1">No cloud backup yet. Use Backup Now to make the first one.</p>
              {/if}
            {/if}
          </div>

          <label class="flex items-center gap-3 cursor-pointer">
            <input
              type="checkbox"
              bind:checked={backup_offsite_audio}
              class="w-4 h-4 rounded border-[var(--border-subtle)] text-[var(--accent)]
                     focus:ring-[var(--ring)] focus:ring-2"
            />
            <div>
              <span class="text-sm font-medium text-[var(--text-primary)]">Include recordings in the cloud backup</span>
              <p class="text-xs text-[var(--text-muted)]">Audio is the largest part. Turn off to keep recordings on this computer only.</p>
            </div>
          </label>

          <div>
            <label for="backup-interval" class="block text-sm font-medium text-[var(--text-primary)] mb-1">
              Auto-backup interval: {backup_interval} hour{backup_interval !== 1 ? 's' : ''}
            </label>
            <input id="backup-interval"
              type="range"
              bind:value={backup_interval}
              min="1" max="24" step="1"
              class="w-full accent-[var(--accent)]"
            />
            <p class="text-xs text-[var(--text-muted)] mt-1">Minimum hours between automatic backups.</p>
          </div>

          <div class="flex items-center gap-3">
            <button
              onclick={async () => {
                backing_up = true;
                try {
                  const result = await api.createBackup();
                  if (result.offsite_error) {
                    addToast(`Database backed up, but the cloud backup failed: ${result.offsite_error}`, 'error');
                  } else if (result.offsite_warning) {
                    addToast(result.offsite_warning, 'error');
                  } else if (result.offsite_copied != null) {
                    addToast(`Backup created, cloud copy updated (${result.offsite_copied} file${result.offsite_copied !== 1 ? 's' : ''} copied)`, 'success');
                  } else {
                    addToast(`Backup created: ${result.filename}`, 'success');
                  }
                  backups = await api.getBackups();
                  await loadOffsiteStatus();
                } catch (e) {
                  addToast(`Backup failed: ${e.message}`, 'error');
                } finally {
                  backing_up = false;
                }
              }}
              disabled={backing_up}
              class="px-4 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm font-medium text-[var(--text-primary)]
                     hover:bg-[var(--bg-surface-hover)] disabled:opacity-50 transition-colors duration-150"
            >
              {backing_up ? 'Backing up...' : 'Backup Now'}
            </button>
          </div>

          {#if backups.length > 0}
            <div>
              <p class="text-sm font-medium text-[var(--text-primary)] mb-2">Recent Backups</p>
              <div class="border border-[var(--border-subtle)] rounded-lg overflow-hidden">
                <table class="w-full text-sm">
                  <thead class="bg-[var(--bg-surface)]">
                    <tr>
                      <th class="px-3 py-2 text-left text-[var(--text-muted)] font-medium">Filename</th>
                      <th class="px-3 py-2 text-left text-[var(--text-muted)] font-medium">Size</th>
                      <th class="px-3 py-2 text-left text-[var(--text-muted)] font-medium">Created</th>
                    </tr>
                  </thead>
                  <tbody>
                    {#each backups.slice(0, 5) as b}
                      <tr class="border-t border-[var(--border-subtle)]">
                        <td class="px-3 py-2 text-[var(--text-primary)] font-mono text-xs">{b.filename}</td>
                        <td class="px-3 py-2 text-[var(--text-secondary)]">{b.size_mb} MB</td>
                        <td class="px-3 py-2 text-[var(--text-secondary)]">{new Date(b.created).toLocaleString()}</td>
                      </tr>
                    {/each}
                  </tbody>
                </table>
              </div>
              {#if backups.length > 5}
                <p class="text-xs text-[var(--text-muted)] mt-1">Showing 5 of {backups.length} backups.</p>
              {/if}
            </div>
          {/if}
        </div>
      </section>

      <!-- Data Retention -->
      <section hidden={section !== 'storage'}>
        <h2 class="text-lg font-semibold text-[var(--text-primary)] mb-1">Data Retention</h2>
        <p class="text-sm text-[var(--text-muted)] mb-4">Automatically delete old files. Set to -1 to keep forever.</p>

        <div class="space-y-4">
          <div>
            <label for="retention-audio-days" class="block text-sm font-medium text-[var(--text-primary)] mb-1">
              Audio recordings: {retention_audio_days === -1 ? 'Keep forever' : `${retention_audio_days} days`}
            </label>
            <input id="retention-audio-days"
              type="range"
              bind:value={retention_audio_days}
              min="-1" max="365" step="1"
              class="w-full accent-[var(--accent)]"
            />
            {#if retention_status?.audio}
              <p class="text-xs text-[var(--text-muted)] mt-1">
                {retention_status.audio.count} file{retention_status.audio.count !== 1 ? 's' : ''}
                {retention_status.audio.oldest_days != null ? ` (oldest: ${retention_status.audio.oldest_days} days)` : ''}
              </p>
            {/if}
          </div>

          <div>
            <label for="retention-transcript-days" class="block text-sm font-medium text-[var(--text-primary)] mb-1">
              Transcripts: {retention_transcript_days === -1 ? 'Keep forever' : `${retention_transcript_days} days`}
            </label>
            <input id="retention-transcript-days"
              type="range"
              bind:value={retention_transcript_days}
              min="-1" max="365" step="1"
              class="w-full accent-[var(--accent)]"
            />
            {#if retention_status?.transcripts}
              <p class="text-xs text-[var(--text-muted)] mt-1">
                {retention_status.transcripts.count} file{retention_status.transcripts.count !== 1 ? 's' : ''}
                {retention_status.transcripts.oldest_days != null ? ` (oldest: ${retention_status.transcripts.oldest_days} days)` : ''}
              </p>
            {/if}
          </div>

          <div>
            <label for="retention-minutes-days" class="block text-sm font-medium text-[var(--text-primary)] mb-1">
              Minutes: {retention_minutes_days === -1 ? 'Keep forever' : `${retention_minutes_days} days`}
            </label>
            <input id="retention-minutes-days"
              type="range"
              bind:value={retention_minutes_days}
              min="-1" max="365" step="1"
              class="w-full accent-[var(--accent)]"
            />
            {#if retention_status?.minutes}
              <p class="text-xs text-[var(--text-muted)] mt-1">
                {retention_status.minutes.count} file{retention_status.minutes.count !== 1 ? 's' : ''}
                {retention_status.minutes.oldest_days != null ? ` (oldest: ${retention_status.minutes.oldest_days} days)` : ''}
              </p>
            {/if}
          </div>

          <div>
            <label for="retention-backup-days" class="block text-sm font-medium text-[var(--text-primary)] mb-1">
              Backups: {retention_backup_days === -1 ? 'Keep forever' : `${retention_backup_days} days`}
            </label>
            <input id="retention-backup-days"
              type="range"
              bind:value={retention_backup_days}
              min="-1" max="365" step="1"
              class="w-full accent-[var(--accent)]"
            />
            {#if retention_status?.backups}
              <p class="text-xs text-[var(--text-muted)] mt-1">
                {retention_status.backups.count} file{retention_status.backups.count !== 1 ? 's' : ''}
                {retention_status.backups.oldest_days != null ? ` (oldest: ${retention_status.backups.oldest_days} days)` : ''}
              </p>
            {/if}
          </div>

          <div class="flex items-center gap-3">
            <button
              onclick={async () => {
                cleaning_up = true;
                try {
                  await saveConfig();
                  const result = await api.runRetentionCleanup();
                  if (result.total > 0) {
                    addToast(`Cleaned up ${result.total} files`, 'success');
                  } else {
                    addToast('No files to clean up', 'info');
                  }
                  retention_status = await api.getRetentionStatus();
                } catch (e) {
                  addToast(`Cleanup failed: ${e.message}`, 'error');
                } finally {
                  cleaning_up = false;
                }
              }}
              disabled={cleaning_up}
              class="px-4 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm font-medium text-[var(--text-primary)]
                     hover:bg-[var(--bg-surface-hover)] disabled:opacity-50 transition-colors duration-150"
            >
              {cleaning_up ? 'Cleaning up...' : 'Run Cleanup Now'}
            </button>
          </div>
        </div>
      </section>

      <!-- Security -->
      <section hidden={section !== 'security'}>
        <h2 class="text-lg font-semibold text-[var(--text-primary)] mb-1">Security</h2>
        <p class="text-sm text-[var(--text-muted)] mb-4">Decide what AI assistants may do, and protect your data with an API key and encryption.</p>

        <div class="space-y-4">
          <label class="flex items-center gap-3 cursor-pointer">
            <input
              type="checkbox"
              bind:checked={security_mcp_read_only}
              class="shrink-0 w-4 h-4 rounded border-[var(--border-subtle)] text-[var(--accent)]
                     focus:ring-[var(--ring)] focus:ring-2"
            />
            <div>
              <span class="text-sm font-medium text-[var(--text-primary)]">Read-only for AI assistants</span>
              <p class="text-xs text-[var(--text-muted)]">
                Assistants connected through MCP can read and search your meetings, but not change actions or notes.
                Applies as soon as you save. After turning it off, start a new session in the assistant.
              </p>
            </div>
          </label>

          <label class="flex items-center gap-3 cursor-pointer">
            <input
              type="checkbox"
              bind:checked={security_encryption_enabled}
              class="w-4 h-4 rounded border-[var(--border-subtle)] text-[var(--accent)]
                     focus:ring-[var(--ring)] focus:ring-2"
            />
            <div>
              <span class="text-sm font-medium text-[var(--text-primary)]">Enable encryption at rest</span>
              <p class="text-xs text-[var(--text-muted)]">Encrypt transcript and minutes files after they are written.</p>
            </div>
          </label>

          <div>
            <label for="security-encryption-key" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Encryption Key</label>
            {#if security_encryption_key_set}
              <p class="mb-2">
                <span class="text-xs px-2 py-1 rounded bg-[color-mix(in_srgb,var(--accent)_15%,transparent)] text-[var(--accent)]">&#x2713; Key set</span>
              </p>
            {/if}
            <div class="flex gap-2">
              <input id="security-encryption-key"
                type={security_encryption_key_visible ? 'text' : 'password'}
                bind:value={security_encryption_key_input}
                placeholder={security_encryption_key_set ? 'Replace key...' : 'Paste or generate a key'}
                autocomplete="off"
                class="flex-1 px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)] font-mono
                       focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
              />
              <button
                type="button"
                onclick={() => security_encryption_key_set ? (replaceKeyOpen = true) : saveEncryptionKey()}
                disabled={saving_encryption_key || !security_encryption_key_input.trim()}
                class="px-3 py-2 bg-fill text-on-fill rounded-lg text-sm font-medium disabled:opacity-50"
              >{saving_encryption_key ? 'Saving...' : 'Save key'}</button>
              <button
                type="button"
                onclick={async () => {
                  generating_key = true;
                  try {
                    const result = await api.generateEncryptionKey();
                    security_encryption_key_input = result.key;
                    security_encryption_key_visible = true;
                    addToast('Copy the key to a safe place, then click Save key.', 'info');
                  } catch (e) {
                    addToast(`Key generation failed: ${e.message}`, 'error');
                  } finally {
                    generating_key = false;
                  }
                }}
                disabled={generating_key}
                class="px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm font-medium text-[var(--text-primary)]
                       hover:bg-[var(--bg-surface-hover)] disabled:opacity-50 transition-colors duration-150 whitespace-nowrap"
              >{generating_key ? 'Generating...' : 'Generate'}</button>
            </div>
            <p class="text-xs text-[var(--text-muted)] mt-1">
              Save a key before you turn encryption on. It is stored in <code class="text-xs bg-[var(--bg-surface)] px-1 py-0.5 rounded">.env</code> as <code class="text-xs bg-[var(--bg-surface)] px-1 py-0.5 rounded">MM_ENCRYPTION_KEY</code> and not shown here again.
            </p>
          </div>

          {#if security_encryption_enabled || security_encryption_key_input}
            <div class="p-3 bg-yellow-50 dark:bg-yellow-900/20 border border-yellow-200 dark:border-yellow-800 rounded-lg">
              <p class="text-sm text-[var(--warning-text)] font-medium">Warning</p>
              <p class="text-xs text-[var(--warning-text)] mt-1">
                Keep a copy of the key in a password manager. Files encrypted with a key can only be read with that same key, so after replacing it, older files and backups still need the old one.
              </p>
            </div>
          {/if}

          <!-- API key authentication -->
          <div class="pt-4 mt-4 border-t border-[var(--border-subtle)]">
            <label class="block text-sm font-medium text-[var(--text-primary)] mb-1">API Key Authentication</label>
            <p class="text-xs text-[var(--text-muted)] mb-3">
              When set, all API requests must include this key in an <code class="text-xs bg-[var(--bg-surface)] px-1 py-0.5 rounded">X-Api-Key</code> header. Prevents unauthorized access to your meeting data.
            </p>

            {#if security_api_key_status.is_set}
              <div class="flex items-center gap-2 mb-2">
                <span class="text-xs px-2 py-1 rounded bg-[color-mix(in_srgb,var(--accent)_15%,transparent)] text-[var(--accent)] font-mono">
                  &#x2713; {security_api_key_status.preview ?? 'set'}
                </span>
                <button
                  type="button"
                  onclick={clearApiKey}
                  disabled={saving_api_key}
                  class="text-xs px-2 py-1 rounded border border-[var(--border-subtle)] text-[var(--text-muted)] hover:text-[var(--text-primary)] disabled:opacity-50"
                >Remove</button>
              </div>
            {/if}
            <div class="flex gap-2">
              <input aria-label="API key"
                type="password"
                bind:value={security_api_key_input}
                placeholder={security_api_key_status.is_set ? 'Replace key...' : 'Paste or type an API key'}
                autocomplete="off"
                class="flex-1 px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)] font-mono
                       focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
              />
              <button
                type="button"
                onclick={saveApiKey}
                disabled={saving_api_key || !security_api_key_input.trim()}
                class="px-3 py-2 bg-fill text-on-fill rounded-lg text-sm font-medium disabled:opacity-50"
              >{saving_api_key ? 'Saving...' : 'Save key'}</button>
              <button
                type="button"
                onclick={async () => {
                  try {
                    const result = await api.generateEncryptionKey();
                    security_api_key_input = result.key;
                    addToast('Random key generated. Click Save to apply.', 'info');
                  } catch (e) {
                    addToast(`Key generation failed: ${e.message}`, 'error');
                  }
                }}
                class="px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm font-medium text-[var(--text-primary)]
                       hover:bg-[var(--bg-surface-hover)] transition-colors duration-150 whitespace-nowrap"
              >Generate</button>
            </div>
            <p class="text-xs text-[var(--text-muted)] mt-1">
              Stored in <code class="text-xs bg-[var(--bg-surface)] px-1 py-0.5 rounded">.env</code> as <code class="text-xs bg-[var(--bg-surface)] px-1 py-0.5 rounded">MM_API_KEY</code>. Restart the server after changing. The key is saved to this browser automatically so the UI keeps working.
            </p>
          </div>
        </div>
      </section>

      <!-- Obsidian -->
      <section hidden={section !== 'export'}>
        <h2 class="text-lg font-semibold text-[var(--text-primary)] mb-1">Obsidian Export</h2>
        <p class="text-sm text-[var(--text-muted)] mb-4">Auto-export meeting minutes to an Obsidian vault.</p>

        <div class="space-y-4">
          <label class="flex items-center gap-3 cursor-pointer">
            <input
              type="checkbox"
              bind:checked={obsidian_enabled}
              class="w-4 h-4 rounded border-[var(--border-subtle)] text-[var(--accent)]
                     focus:ring-[var(--ring)] focus:ring-2"
            />
            <div>
              <span class="text-sm font-medium text-[var(--text-primary)]">Enable Obsidian export</span>
              <p class="text-xs text-[var(--text-muted)]">Export minutes as Markdown with YAML frontmatter after each pipeline run.</p>
            </div>
          </label>

          <div>
            <label for="obsidian-vault-path" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Vault Path</label>
            <input id="obsidian-vault-path"
              type="text"
              bind:value={obsidian_vault_path}
              placeholder="~/Documents/Obsidian Vault"
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)] font-mono
                     focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
            />
            <p class="text-xs text-[var(--text-muted)] mt-1">Absolute path to your Obsidian vault root folder.</p>
          </div>

          <div class="flex items-center gap-3">
            <button
              onclick={async () => {
                testing_obsidian = true;
                try {
                  // Save first, so the server has the vault path
                  if (dirty) await saveConfig();
                  const result = await api.testObsidian();
                  if (result.success) {
                    addToast(`Test note written: ${result.path}`, 'success');
                  } else {
                    addToast(`Obsidian test failed: ${result.error}`, 'error');
                  }
                } catch (e) {
                  addToast(`Obsidian test failed: ${e.message}`, 'error');
                } finally {
                  testing_obsidian = false;
                }
              }}
              disabled={testing_obsidian || !obsidian_vault_path}
              class="px-4 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm font-medium text-[var(--text-primary)]
                     hover:bg-[var(--bg-surface-hover)] disabled:opacity-50 transition-colors duration-150"
            >
              {testing_obsidian ? 'Testing...' : 'Test Connection'}
            </button>
          </div>
        </div>
      </section>

      <!-- Notifications -->
      <section hidden={section !== 'general'}>
        <h2 class="text-lg font-semibold text-[var(--text-primary)] mb-1">Notifications</h2>
        <p class="text-sm text-[var(--text-muted)] mb-4">Desktop notifications on pipeline events (macOS only).</p>

        <div class="space-y-4">
          <div>
            <label for="notifications-enabled" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Enabled</label>
            <select id="notifications-enabled"
              value={notifications_enabled === null ? 'auto' : notifications_enabled ? 'on' : 'off'}
              onchange={(e) => {
                const v = e.target.value;
                notifications_enabled = v === 'auto' ? null : v === 'on';
              }}
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                     focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
            >
              <option value="auto">Auto (on for macOS, off elsewhere)</option>
              <option value="on">Always on</option>
              <option value="off">Always off</option>
            </select>
          </div>

          <label class="flex items-start gap-3 cursor-pointer">
            <input
              type="checkbox"
              bind:checked={notifications_sound}
              class="mt-0.5 w-4 h-4 rounded border-[var(--border-subtle)] text-[var(--accent)]
                     focus:ring-[var(--ring)] focus:ring-2"
            />
            <div>
              <span class="text-sm font-medium text-[var(--text-primary)]">Play sound</span>
              <p class="text-xs text-[var(--text-muted)]">Play the default notification sound.</p>
            </div>
          </label>

          <div>
            <label for="notifications-click-url-base" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Click URL base</label>
            <input id="notifications-click-url-base"
              type="text"
              bind:value={notifications_click_url_base}
              placeholder="http://localhost:8080/meeting"
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)] font-mono
                     focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
            />
            <p class="text-xs text-[var(--text-muted)] mt-1">Meeting ID is appended to this URL when the user clicks a notification.</p>
          </div>
        </div>
      </section>

      <!-- Export -->
      <section hidden={section !== 'export'}>
        <h2 class="text-lg font-semibold text-[var(--text-primary)] mb-1">Export</h2>
        <p class="text-sm text-[var(--text-muted)] mb-4">Default output location for CLI exports (PDF, DOCX, Obsidian).</p>

        <div>
          <label for="export-default-out-dir" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Default Output Directory</label>
          <input id="export-default-out-dir"
            type="text"
            bind:value={export_default_out_dir}
            placeholder="data/exports"
            class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)] font-mono
                   focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
          />
          <p class="text-xs text-[var(--text-muted)] mt-1">Relative paths resolve against <code class="text-xs">data_dir</code>.</p>
        </div>
      </section>

      <!-- Advanced -->
      <section hidden={section !== 'advanced'}>
        <h2 class="text-lg font-semibold text-[var(--text-primary)] mb-1">Advanced</h2>
        <p class="text-sm text-[var(--text-muted)] mb-4">Infrastructure settings. Changes to server bindings, log level, and disk tuning require a service restart.</p>

        <div class="space-y-4 p-4 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg">

          <div>
            <label for="log-level" class="block text-sm font-medium text-[var(--text-primary)] mb-1">Log level</label>
            <select id="log-level"
              bind:value={log_level}
              class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                     focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
            >
              <option value="DEBUG">DEBUG</option>
              <option value="INFO">INFO</option>
              <option value="WARNING">WARNING</option>
              <option value="ERROR">ERROR</option>
            </select>
          </div>

          <div class="pt-2 border-t border-[var(--border-subtle)]">
            <p class="text-sm font-medium text-[var(--text-primary)] mb-2">HTTP Server</p>
            <p class="text-xs text-[var(--warning-text)] mb-2">Changing host/port/CORS requires restarting <code>mm serve</code>.</p>
            <div class="grid grid-cols-2 gap-3">
              <div>
                <label for="api-host" class="block text-xs text-[var(--text-muted)] mb-1">Host</label>
                <input id="api-host"
                  type="text"
                  bind:value={api_host}
                  placeholder="127.0.0.1"
                  class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)] font-mono
                         focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                />
              </div>
              <div>
                <label for="api-port" class="block text-xs text-[var(--text-muted)] mb-1">Port</label>
                <input id="api-port"
                  type="number"
                  bind:value={api_port}
                  min="1" max="65535" step="1"
                  class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                         focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                />
              </div>
            </div>
            <div class="mt-2">
              <label for="api-cors-text" class="block text-xs text-[var(--text-muted)] mb-1">CORS origins (one per line)</label>
              <textarea id="api-cors-text"
                bind:value={api_cors_text}
                rows="4"
                placeholder="http://localhost:8080"
                class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)] font-mono
                       focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
              ></textarea>
            </div>
          </div>

          <div class="pt-2 border-t border-[var(--border-subtle)]">
            <p class="text-sm font-medium text-[var(--text-primary)] mb-2">Disk Watchdog</p>
            <p class="text-xs text-[var(--text-muted)] mb-2">Pre-flight disk space + mid-recording watchdog tuning.</p>
            <div class="grid grid-cols-2 gap-3">
              <div>
                <label for="disk-default-planned-minutes" class="block text-xs text-[var(--text-muted)] mb-1">Default planned minutes</label>
                <input id="disk-default-planned-minutes"
                  type="number"
                  bind:value={disk_default_planned_minutes}
                  min="5" max="480" step="5"
                  class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                         focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                />
              </div>
              <div>
                <label for="disk-flac-compression-factor" class="block text-xs text-[var(--text-muted)] mb-1">FLAC compression factor</label>
                <input id="disk-flac-compression-factor"
                  type="number"
                  bind:value={disk_flac_compression_factor}
                  min="0.3" max="1.0" step="0.05"
                  class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                         focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                />
              </div>
              <div>
                <label for="disk-watchdog-interval-seconds" class="block text-xs text-[var(--text-muted)] mb-1">Watchdog interval (seconds)</label>
                <input id="disk-watchdog-interval-seconds"
                  type="number"
                  bind:value={disk_watchdog_interval_seconds}
                  min="5" max="300" step="5"
                  class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                         focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                />
              </div>
              <div>
                <label for="disk-watchdog-graceful-stop-factor" class="block text-xs text-[var(--text-muted)] mb-1">Graceful-stop factor</label>
                <input id="disk-watchdog-graceful-stop-factor"
                  type="number"
                  bind:value={disk_watchdog_graceful_stop_factor}
                  min="0.1" max="1.0" step="0.1"
                  class="w-full px-3 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                         focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
                />
              </div>
            </div>
          </div>

        </div>
      </section>

      <!-- Appearance -->
      <section hidden={section !== 'general'}>
        <h2 class="text-lg font-semibold text-[var(--text-primary)] mb-1">Appearance</h2>
        <p class="text-sm text-[var(--text-muted)] mb-4">UI preferences.</p>

        <label class="flex items-center gap-3 cursor-pointer">
          <input
            type="checkbox"
            checked={$theme === 'dark'}
            onchange={() => theme.toggle()}
            class="w-4 h-4 rounded border-[var(--border-subtle)] text-[var(--accent)]
                   focus:ring-[var(--ring)] focus:ring-2"
          />
          <div>
            <span class="text-sm font-medium text-[var(--text-primary)]">Dark mode</span>
            <p class="text-xs text-[var(--text-muted)]">Use dark color scheme.</p>
          </div>
        </label>
      </section>

    </div>
      {#if dirty}
        <div class="sticky -bottom-6 z-10 mt-8 -mb-6 py-4 flex items-center gap-3 bg-[var(--bg-primary)] border-t border-[var(--border-subtle)]">
          <button
            onclick={saveConfig}
            disabled={saving}
            class="px-5 py-2 bg-fill text-on-fill rounded-lg text-sm font-medium
                   hover:bg-fill-hover disabled:opacity-50 transition-colors duration-150"
          >
            {saving ? 'Saving…' : 'Save'}
          </button>
          <button
            onclick={loadConfig}
            disabled={saving}
            class="px-3 py-2 text-sm text-[var(--text-secondary)] hover:text-[var(--text-primary)] disabled:opacity-50"
          >
            Undo changes
          </button>
          <span class="text-sm text-[var(--text-muted)]" role="status">You have unsaved changes</span>
        </div>
      {/if}
    </div>
    </div>
  {/if}
</div>

<ConfirmModal
  bind:open={leaveOpen}
  title="Leave without saving?"
  message="You changed settings that are not saved yet. Those changes will be lost."
  confirmLabel="Leave"
  cancelLabel="Stay"
  danger={true}
  onConfirm={() => goto(leavingTo)}
  onCancel={() => { leavingTo = null; }}
/>

<ConfirmModal
  bind:open={replaceKeyOpen}
  title="Replace the encryption key?"
  message="The current key is erased and can't be shown again. Files and backups encrypted with it can't be opened without it. Continue only if you have a copy (it is in .env as MM_ENCRYPTION_KEY)."
  confirmLabel="Replace key"
  danger={true}
  onConfirm={saveEncryptionKey}
/>
