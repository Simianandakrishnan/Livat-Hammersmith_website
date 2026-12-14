// ---------------------------------------------------------------------------
// VOICE SEARCH: language understanding + recognition controller
//  * Language: "Auto" starts with the last language that worked / the browser's
//    languages and, if the speech is not understood, moves on to the next
//    language by itself (the Web Speech API cannot detect a language on its own).
//    Whatever language is heard is translated to catalogue keywords
//    (VNLU.extract), so results appear no matter which language was spoken.
//  * Natural requests: "where can i buy coffee", "i'm hungry", "do you sell
//    trainers" ... are reduced to the keywords that matter.
//  * Far / faint speech: longer listening windows, silent auto-restart, up to 8
//    alternatives per phrase ranked against the catalogue, fuzzy/phonetic repair
//    against the site's own words, and a live mic-level coach.
// ---------------------------------------------------------------------------
const VOICE_CFG = __VOICE_CFG__;
__VOICE_NLU__
const VNLU = createVoiceNLU(VOICE_CFG);
const VOICE_MOBILE_UA = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent || '');
const VOICE_MAX_AUTO_TRIES = 3;
const VOICE_NO_SPEECH_WINDOW_MS = 14000;
const VOICE_STORE_LANG = 'livat_voice_lang';
const VOICE_STORE_LAST = 'livat_voice_last_ok';
const voiceLangChip = document.getElementById('voice-lang-chip');
const voiceLevelEl = document.getElementById('voice-level');
const voiceTrySub = document.getElementById('voice-try-sub');

let voiceWanted = false;        // the user wants the microphone open
let voiceFatal = false;         // permission / device problem: do not retry
let voiceTries = [];            // languages tried during this press of the mic
let voiceCurrentLang = 'en-GB';
let voiceDetectedLang = '';
let voiceAttemptStart = 0;
let voiceLastInterp = null;
let voiceCorrector = null;
let voiceMeter = null;
let voiceRetryMsg = '';         // 'Didn't catch that - trying X' stays visible until speech arrives

function voiceStoreGet(key) { try { return localStorage.getItem(key) || ''; } catch (e) { return ''; } }
function voiceStoreSet(key, value) { try { localStorage.setItem(key, value); } catch (e) {} }

try {
    const savedLang = voiceStoreGet(VOICE_STORE_LANG);
    if (savedLang && voiceLangSelect && Array.from(voiceLangSelect.options).some(o => o.value === savedLang)) {
        voiceLangSelect.value = savedLang;
    }
} catch (e) {}

function getSelectedVoiceLang() {
    return voiceLangSelect && voiceLangSelect.value ? voiceLangSelect.value : 'auto';
}
function voiceIsAuto() { return getSelectedVoiceLang() === 'auto'; }

function normalizeSpeechLang(l) {
    if (!l || !voiceLangSelect) return l || '';
    const opts = Array.from(voiceLangSelect.options).filter(o => o.value !== 'auto');
    const exact = opts.find(o => o.value.toLowerCase() === String(l).toLowerCase());
    if (exact) return exact.value;
    const primary = String(l).split('-')[0].toLowerCase();
    const near = opts.find(o => o.value.split('-')[0].toLowerCase() === primary);
    return near ? near.value : l;
}

// Languages to try in Auto mode: last one that worked, the browser's languages,
// then the common fallbacks.
function autoLangOrder() {
    const out = [];
    const add = c => { if (c && out.indexOf(c) < 0) out.push(c); };
    add(voiceStoreGet(VOICE_STORE_LAST));
    const nav = (navigator.languages && navigator.languages.length) ? Array.from(navigator.languages) : [navigator.language];
    nav.forEach(l => add(normalizeSpeechLang(l)));
    (VOICE_CFG.autoFallback || []).forEach(add);
    return out;
}
function nextAutoLang() {
    const triedPrimary = voiceTries.map(c => c.split('-')[0]);
    return autoLangOrder().find(c => triedPrimary.indexOf(c.split('-')[0]) < 0) || '';
}

function currentUiLang() {
    const sel = getSelectedVoiceLang();
    if (sel !== 'auto') return sel;
    return voiceDetectedLang || normalizeSpeechLang(navigator.language) || 'en-GB';
}
function VUI() { return VNLU.ui(currentUiLang()); }

function applyVoiceUi() {
    const t = VUI();
    const primary = currentUiLang().split('-')[0].toLowerCase();
    if (voiceBanner) voiceBanner.dir = (primary === 'ar' || primary === 'ur') ? 'rtl' : 'ltr';
    if (voiceTrySub) voiceTrySub.textContent = t.trySaying;
    if (voiceRetryBtn) voiceRetryBtn.textContent = t.tryAgain;
}

function showLangChip(code, auto) {
    if (!voiceLangChip) return;
    if (!code) { voiceLangChip.textContent = ''; voiceLangChip.classList.remove('visible'); return; }
    voiceLangChip.textContent = VNLU.langLabel(code) + (auto ? ' \u00b7 Auto' : '');
    voiceLangChip.classList.add('visible');
}

function clearVoiceTimers() {
    if (voiceSilenceTimer) { clearTimeout(voiceSilenceTimer); voiceSilenceTimer = null; }
    if (voicePauseTimer) { clearTimeout(voicePauseTimer); voicePauseTimer = null; }
}

function showVoiceTry(show, titleText) {
    if (!voiceTryBox) return;
    if (titleText && voiceTryTitle) voiceTryTitle.textContent = titleText;
    voiceTryBox.classList.toggle('visible', Boolean(show));
}

function setVoiceVisual(activeState) {
    document.body.classList.toggle('voice-active', activeState);
    if (voiceBox) voiceBox.classList.toggle('listening', activeState);
    if (voiceButton) voiceButton.classList.toggle('listening', activeState);
}

function showVoiceBanner(mode, text, hint, autoHideMs) {
    if (voiceBannerTimer) { clearTimeout(voiceBannerTimer); voiceBannerTimer = null; }
    if (!voiceBanner) return;
    voiceBanner.className = mode ? ('visible ' + mode) : '';
    if (voiceBannerText) voiceBannerText.textContent = text || '';
    if (voiceBannerHint) voiceBannerHint.textContent = hint || '';
    if (!mode) showLangChip('');
    if (autoHideMs && mode) {
        voiceBannerTimer = setTimeout(() => {
            if (!voiceListening && voiceBanner) voiceBanner.className = '';
        }, autoHideMs);
    }
}

// ---- natural-language helpers (shared lexicon, see voice_lexicon.py) ----
function cleanSpokenQuery(raw) { return VNLU.cleanSpoken(raw); }
function extractSearchIntent(raw) { return VNLU.extract(raw); }

function getVoiceCorrector() {
    if (voiceCorrector) return voiceCorrector;
    const words = [];
    Object.keys(BRANDS).forEach(k => k.split(' ').forEach(w => words.push(w)));
    Object.keys(SYN).forEach(k => words.push(k));
    DATA.forEach(r => { if (r._t) r._t.split(' ').forEach(w => words.push(w)); });
    voiceCorrector = VNLU.makeCorrector(words);
    return voiceCorrector;
}

// 2 = clear catalogue/brand/category match, 1 = weak match, 0 = nothing found
function matchQuality(query) {
    const s = norm(query);
    if (!s) return 0;
    const terms = s.split(' ').filter(Boolean);
    if (intentOf(s)) return 2;
    let top = 0;
    for (const r of DATA) { const n = score(r, s, terms); if (n > top) top = n; }
    if (top >= 40) return 2;
    if (top > 0 || related(s, terms).items.length > 0) return 1;
    return 0;
}

// Rank every alternative the speech engine offers; repair near-misses
// ("cuffy" -> "coffee") with the site's own vocabulary when nothing matched.
function interpretAlternatives(alts) {
    let best = null;
    alts.forEach((a, rank) => {
        const base = extractSearchIntent(a.text);
        if (!base) return;
        let cand = { raw: String(a.text || '').trim(), query: base, conf: a.conf || 0, quality: matchQuality(base), corrected: false };
        if (cand.quality < 2) {
            const fixed = getVoiceCorrector().correct(base);
            if (fixed.changed) {
                const q2 = matchQuality(fixed.text);
                if (q2 > cand.quality) { cand.query = fixed.text; cand.quality = q2; cand.corrected = true; }
            }
        }
        // Leftover words the catalogue has never heard of ("fine coffee") make a
        // candidate less likely than a clean one ("coffee").
        const corrector = getVoiceCorrector();
        const unknown = cand.query.split(' ').filter(w => /^[a-z]{3,}$/.test(w) && !corrector.isKnown(w)).length;
        cand.score = cand.quality * 2 + cand.conf - 0.3 * unknown - rank * 0.01;
        if (!best || cand.score > best.score) best = cand;
    });
    if (best) return best;
    const first = alts[0] ? String(alts[0].text || '').trim() : '';
    return { raw: first, query: first, conf: alts[0] ? (alts[0].conf || 0) : 0, quality: 0, corrected: false, score: 0 };
}
function interpretResult(res) {
    const alts = [];
    for (let j = 0; j < res.length && j < 8; j++) {
        alts.push({ text: res[j].transcript, conf: typeof res[j].confidence === 'number' ? res[j].confidence : 0 });
    }
    return interpretAlternatives(alts);
}

// ---- far-field coach: live mic level (desktop only; phones keep one mic client) ----
function paintVoiceLevel(rms) {
    if (!voiceLevelEl) return;
    voiceLevelEl.style.setProperty('--lvl', String(Math.max(0, Math.min(1, rms * 8))));
}
function micIsFaint() {
    return Boolean(voiceMeter) && voiceMeter.recent.length >= 12 && voiceMeter.peak > 0.008 && voiceMeter.peak < 0.035;
}
function stopVoiceMeter() {
    const m = voiceMeter;
    voiceMeter = null;
    if (voiceLevelEl) voiceLevelEl.classList.remove('active');
    paintVoiceLevel(0);
    if (!m) return;
    try { clearInterval(m.timer); } catch (e) {}
    try { m.stream.getTracks().forEach(t => t.stop()); } catch (e) {}
    try { m.ctx.close(); } catch (e) {}
}
function startVoiceMeter() {
    stopVoiceMeter();
    if (VOICE_MOBILE_UA || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return;
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } })
        .then(stream => {
            if (!voiceWanted) { stream.getTracks().forEach(t => t.stop()); return; }
            const ctx = new AC();
            const analyser = ctx.createAnalyser();
            analyser.fftSize = 1024;
            ctx.createMediaStreamSource(stream).connect(analyser);
            const buf = new Uint8Array(analyser.fftSize);
            const m = { stream, ctx, timer: null, recent: [], peak: 0 };
            m.timer = setInterval(() => {
                analyser.getByteTimeDomainData(buf);
                let sum = 0;
                for (let i = 0; i < buf.length; i++) { const v = (buf[i] - 128) / 128; sum += v * v; }
                const rms = Math.sqrt(sum / buf.length);
                m.recent.push(rms);
                if (m.recent.length > 25) m.recent.shift();
                m.peak = Math.max.apply(null, m.recent);
                paintVoiceLevel(rms);
                if (voiceWanted && voiceListening && !voiceGotSpeech && micIsFaint()) {
                    if (voiceBannerHint) voiceBannerHint.textContent = VUI().farHint;
                }
            }, 120);
            voiceMeter = m;
            if (voiceLevelEl) voiceLevelEl.classList.add('active');
        })
        .catch(() => {});
}

function getSpeechRecognitionCtor() {
    try {
        if (window.top && (window.top.SpeechRecognition || window.top.webkitSpeechRecognition)) {
            return window.top.SpeechRecognition || window.top.webkitSpeechRecognition;
        }
    } catch (e) {}
    try {
        if (window.parent && (window.parent.SpeechRecognition || window.parent.webkitSpeechRecognition)) {
            return window.parent.SpeechRecognition || window.parent.webkitSpeechRecognition;
        }
    } catch (e) {}
    return window.SpeechRecognition || window.webkitSpeechRecognition || null;
}

function finishVoiceSession() {
    voiceWanted = false;
    clearVoiceTimers();
    stopVoiceMeter();
    voiceListening = false;
    setVoiceVisual(false);
    voiceButton.setAttribute('aria-label', 'Start voice search');
    voiceButton.title = 'Search by voice';
}

function reportNoSpeech(titleOverride, showCoachHint) {
    const t = VUI();
    const msg = titleOverride || t.noHear;
    finishVoiceSession();
    voiceStatus.textContent = msg;
    voiceButton.title = msg;
    showVoiceBanner('error', msg, showCoachHint ? t.farHint : '', 0);
    showVoiceTry(true, msg);
}

function finishVoiceSuccess() {
    const interp = voiceLastInterp;
    const t = VUI();
    finishVoiceSession();
    const extracted = (q.value || '').trim() || (interp && interp.query) || '';
    if (voiceIsAuto() && interp && (interp.quality >= 1 || interp.conf >= 0.6)) {
        voiceStoreSet(VOICE_STORE_LAST, voiceCurrentLang);
    }
    render();
    if (shown.length) { active = 0; highlight(); }
    showVoiceTry(false);
    const same = voiceLastRaw && norm(voiceLastRaw) === norm(extracted);
    const note = same
        ? (t.heard + ' \u201c' + extracted + '\u201d')
        : (t.heard + ' \u201c' + voiceLastRaw + '\u201d \u2014 ' + t.showing + ' \u201c' + extracted + '\u201d');
    voiceStatus.textContent = note;
    showVoiceBanner('done', note, t.pickMatch, 0);
    showLangChip(voiceDetectedLang || voiceCurrentLang, voiceIsAuto());
}

// Auto mode: nothing understood in this language -> try the next one.
function tryNextAutoLanguage() {
    const next = nextAutoLang();
    if (!next || voiceTries.length >= VOICE_MAX_AUTO_TRIES) return false;
    voiceTries.push(next);
    voiceGotSpeech = false;
    voiceLastInterp = null;
    voiceLastRaw = '';
    q.value = '';
    render();
    const t = VUI();
    voiceRetryMsg = t.retryLang + ' ' + VNLU.langLabel(next) + '\u2026';
    showVoiceBanner('listening', voiceRetryMsg, t.listening);
    showLangChip(next, true);
    voiceStatus.textContent = t.retryLang + ' ' + VNLU.langLabel(next);
    setTimeout(() => { if (voiceWanted) startRecognitionSession(next, false); }, 250);
    return true;
}

function startRecognitionSession(lang, keepAttempt) {
    const Ctor = getSpeechRecognitionCtor();
    if (!Ctor) { reportNoSpeech('Voice search is not supported in this browser. Try Chrome or Edge.'); return; }
    let rec;
    try {
        rec = new Ctor();
    } catch (error) {
        reportNoSpeech(VUI().noHear);
        return;
    }
    voiceRecognition = rec;
    voiceCurrentLang = lang;
    rec.lang = lang;
    rec.continuous = true;
    rec.interimResults = true;
    rec.maxAlternatives = 8;
    if (!keepAttempt) voiceAttemptStart = Date.now();

    rec.onstart = () => {
        if (rec !== voiceRecognition) return;
        voiceListening = true;
        setVoiceVisual(true);
        voiceButton.setAttribute('aria-label', 'Stop voice search');
        voiceButton.title = 'Listening... click to stop';
        const t = VUI();
        voiceStatus.textContent = t.listening;
        if (!voiceGotSpeech) {
            if (voiceRetryMsg) showVoiceBanner('listening', voiceRetryMsg, t.listening);
            else showVoiceBanner('listening', t.listening, t.tapDone);
        }
        showLangChip(lang, voiceIsAuto());
        if (voiceSilenceTimer) clearTimeout(voiceSilenceTimer);
        const remaining = Math.max(1500, VOICE_NO_SPEECH_WINDOW_MS - (Date.now() - voiceAttemptStart));
        voiceSilenceTimer = setTimeout(() => {
            if (voiceListening && !voiceGotSpeech) { try { rec.stop(); } catch (e) {} }
        }, remaining);
    };

    rec.onresult = (event) => {
        if (rec !== voiceRecognition) return;
        const raws = [];
        const queries = [];
        let finals = 0, confSum = 0, hasInterim = false, last = null;
        for (let i = 0; i < event.results.length; i++) {
            const res = event.results[i];
            const interp = interpretResult(res);
            if (!interp.raw) continue;
            raws.push(interp.raw);
            if (interp.query) queries.push(interp.query);
            last = interp;
            if (res.isFinal) { finals++; confSum += interp.conf; } else { hasInterim = true; }
        }
        const combinedRaw = raws.join(' ').trim();
        if (!combinedRaw) return;
        voiceGotSpeech = true;
        voiceRetryMsg = '';
        voiceLastRaw = combinedRaw;
        voiceLastInterp = last;
        if (finals) voiceLastInterp = Object.assign({}, last, { conf: confSum / finals });
        if (voiceSilenceTimer) { clearTimeout(voiceSilenceTimer); voiceSilenceTimer = null; }

        const det = VNLU.detectLanguage(combinedRaw);
        voiceDetectedLang = (det && det.indexOf('en') !== 0) ? det : lang;
        applyVoiceUi();
        const t = VUI();

        const tokens = Array.from(new Set(queries.join(' ').split(' ').filter(Boolean)));
        const extracted = tokens.join(' ') || combinedRaw;
        q.value = extracted;
        setOpen(true);
        render();
        if (shown.length) { active = 0; highlight(); }
        voiceStatus.textContent = t.heard + ': ' + combinedRaw;

        const faint = micIsFaint() || (last && last.conf > 0 && last.conf < 0.5);
        let hint = t.searching + ' \u201c' + extracted + '\u201d';
        if (last && last.corrected) hint = t.didYouMean + ' \u201c' + extracted + '\u201d?';
        if (faint) hint = t.farHint;
        showVoiceBanner('listening', t.hearing + ': \u201c' + combinedRaw + '\u201d', hint);
        showLangChip(voiceDetectedLang, voiceIsAuto());

        if (voicePauseTimer) clearTimeout(voicePauseTimer);
        const hasFinalOnly = finals > 0 && !hasInterim;
        // Faint speech gets extra time. But a final, unmatched, low-confidence
        // phrase in Auto mode is probably the wrong language: switch quickly.
        const probablyWrongLang = voiceIsAuto() && hasFinalOnly && voiceLastInterp &&
            voiceLastInterp.quality === 0 && voiceLastInterp.conf < 0.6 && voiceTries.length < VOICE_MAX_AUTO_TRIES;
        const pauseMs = probablyWrongLang ? 1400 : (hasFinalOnly ? 2200 : 3200) + (faint ? 1200 : 0);
        voicePauseTimer = setTimeout(() => {
            if (voiceListening) { try { rec.stop(); } catch (e) {} }
        }, pauseMs);
    };

    rec.onerror = (event) => {
        if (rec !== voiceRecognition) return;
        const code = event && event.error;
        if (code === 'no-speech' || code === 'aborted') return; // onend decides (restart / next language)
        if (code === 'language-not-supported' && voiceIsAuto() && tryNextAutoLanguage()) {
            voiceRecognition = null;
            return;
        }
        const t = VUI();
        const messages = {
            'not-allowed': 'Microphone permission denied. Please allow microphone access.',
            'service-not-allowed': 'Microphone access is blocked by browser settings.',
            'audio-capture': 'No microphone found on this device.',
            'network': 'Speech recognition needs an internet connection.',
            'language-not-supported': 'This language is not supported by your browser\u2019s speech recognition.'
        };
        voiceFatal = true;
        reportNoSpeech(messages[code] || t.noHear);
    };

    rec.onend = () => {
        if (rec !== voiceRecognition) return;
        clearVoiceTimers();
        voiceListening = false;
        if (voiceFatal) return;

        if (!voiceGotSpeech) {
            const elapsed = Date.now() - voiceAttemptStart;
            if (voiceWanted && elapsed < VOICE_NO_SPEECH_WINDOW_MS) {
                // The browser closed the session early (silence). Keep listening quietly.
                setTimeout(() => {
                    if (voiceWanted && rec === voiceRecognition) startRecognitionSession(lang, true);
                }, 120);
                return;
            }
            if (voiceWanted && voiceIsAuto() && tryNextAutoLanguage()) return;
            reportNoSpeech('', true);
            return;
        }

        // Speech heard. In Auto mode, retry another language only when the
        // engine was unsure AND nothing in the catalogue matched.
        const interp = voiceLastInterp;
        if (voiceWanted && voiceIsAuto() && interp && interp.quality === 0 && interp.conf < 0.6 && tryNextAutoLanguage()) return;
        finishVoiceSuccess();
    };

    try {
        rec.start();
    } catch (error) {
        voiceRecognition = null;
        reportNoSpeech(VUI().noHear);
    }
}

// The user tapped the mic to finish: never start another language after this.
function stopVoiceSearch() {
    clearVoiceTimers();
    voiceWanted = false;
    if (voiceRecognition && voiceListening) {
        try { voiceRecognition.stop(); } catch (e) {}
    } else {
        abortVoiceSearch();
        finishVoiceSession();
        showVoiceBanner('', '', '');
    }
}

function abortVoiceSearch() {
    const rec = voiceRecognition;
    voiceRecognition = null;
    voiceWanted = false;
    voiceListening = false;
    clearVoiceTimers();
    stopVoiceMeter();
    if (rec) { try { rec.abort(); } catch (e) {} }
}

function toggleVoiceSearch() {
    if (voiceListening || voiceWanted) { stopVoiceSearch(); return; }

    const Ctor = getSpeechRecognitionCtor();
    document.body.classList.add('voice-modal');
    setOpen(true);
    applyVoiceUi();

    if (!Ctor) {
        const msg = 'Voice search is not supported in this browser. Try Chrome or Edge.';
        voiceStatus.textContent = msg;
        voiceButton.title = msg;
        showVoiceBanner('error', msg, '', 0);
        showVoiceTry(true, "Sorry, I couldn't start voice search.");
        return;
    }

    q.value = '';
    render();
    showVoiceTry(false);
    voiceGotSpeech = false;
    voiceFatal = false;
    voiceLastRaw = '';
    voiceLastInterp = null;
    voiceDetectedLang = '';
    voiceTries = [];
    voiceRetryMsg = '';
    voiceWanted = true;

    const selected = getSelectedVoiceLang();
    const lang = selected === 'auto' ? (autoLangOrder()[0] || 'en-GB') : selected;
    voiceTries.push(lang);
    const t = VUI();
    setVoiceVisual(true);
    showVoiceBanner('listening', t.listening, t.tapDone);
    showLangChip(lang, selected === 'auto');
    startVoiceMeter();
    startRecognitionSession(lang, false);
}

if (voiceButton) {
    voiceButton.addEventListener('click', (e) => {
        e.stopPropagation();
        toggleVoiceSearch();
    });
}
if (voiceRetryBtn) {
    voiceRetryBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        toggleVoiceSearch();
    });
}
// Changing the language re-applies the UI language and starts listening in the
// new language straight away (restarting if the mic was already open).
if (voiceLangSelect) {
    voiceLangSelect.addEventListener('change', (e) => {
        e.stopPropagation();
        voiceStoreSet(VOICE_STORE_LANG, voiceLangSelect.value);
        voiceDetectedLang = '';
        applyVoiceUi();
        showLangChip(voiceIsAuto() ? '' : getSelectedVoiceLang(), false);
        const modalOpen = voiceBanner && voiceBanner.classList.contains('visible');
        if (voiceListening || voiceWanted) {
            abortVoiceSearch();
            finishVoiceSession();
            setTimeout(toggleVoiceSearch, 200);
        } else if (modalOpen) {
            setTimeout(toggleVoiceSearch, 200);
        }
    });
}
if (voiceTryBox) {
    voiceTryBox.querySelectorAll('.voice-try-chip').forEach(chip => {
        chip.addEventListener('click', (e) => {
            e.stopPropagation();
            const phrase = chip.getAttribute('data-say') || chip.textContent || '';
            const extracted = extractSearchIntent(phrase) || phrase;
            q.value = extracted;
            showVoiceTry(false);
            setOpen(true);
            render();
            if (shown.length) { active = 0; highlight(); }
            showVoiceBanner('done', VUI().heard + ' \u201c' + phrase + '\u201d \u2014 ' + VUI().showing + ' \u201c' + extracted + '\u201d', VUI().pickMatch, 0);
        });
    });
}
applyVoiceUi();
