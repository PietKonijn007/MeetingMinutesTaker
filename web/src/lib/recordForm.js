/**
 * What is typed on the Record page, kept for this browser tab so it survives
 * visiting other pages. `meetingId` says which recording it belongs to; it is
 * missing for things filled in before a recording starts.
 */
const KEY = 'record-form-v1';

export function loadForm() {
  try {
    const form = JSON.parse(sessionStorage.getItem(KEY));
    return form && typeof form === 'object' ? form : null;
  } catch {
    return null;
  }
}

export function storeForm(form) {
  try { sessionStorage.setItem(KEY, JSON.stringify(form)); } catch {}
}

export function clearForm() {
  try { sessionStorage.removeItem(KEY); } catch {}
}

/** The names in a comma-separated list. */
export function splitNames(text) {
  return (text || '').split(',').map((s) => s.trim()).filter(Boolean);
}

/** With six or more names you usually can't be sure that is everyone. */
export function probablyComplete(names) {
  return names.length > 0 && names.length <= 5;
}

/**
 * The form as the server stores it. Empty fields are included, so that text
 * which was saved earlier and then deleted is cleared there too.
 */
export function formToBody(form) {
  return {
    title: (form.meetingTitle || '').trim(),
    notes: (form.meetingNotes || '').trim(),
    speakers: (form.speakerNames || '').trim(),
    speakers_complete: form.speakersComplete ?? true,
    instructions: (form.customInstructions || '').trim(),
    meeting_type: form.selectedMeetingType || '',
  };
}
