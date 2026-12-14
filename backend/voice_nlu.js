/* Voice-search language understanding (pure functions, no DOM).
 *
 * Mirrors voice_lexicon.py. The configuration object comes from
 * voice_lexicon.browser_config(), so Python and the browser share one lexicon.
 * Loaded inline into the search widget and unit-tested under Node.
 */
function createVoiceNLU(cfg) {
    'use strict';

    const LATIN_MARK = /[\u0300-\u036f]/g;

    function fold(text) {
        const v = String(text == null ? '' : text).normalize('NFKC').toLowerCase().replace(/\u2019/g, "'");
        return v.normalize('NFD').replace(LATIN_MARK, '').normalize('NFC');
    }
    const nfc = w => String(w).normalize('NFKC').normalize('NFC');
    const isLatinEntry = w => /^[a-z0-9 ]+$/.test(fold(w));
    const isLatinToken = t => /^[a-z0-9&]+$/.test(t);
    const escRe = s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const uniq = a => Array.from(new Set(a));

    const passthrough = new Set(cfg.englishPassthrough || []);
    const fillerWords = new Set((cfg.fillerWords || []).map(fold));
    const softFillers = new Set((cfg.softFillers || []).map(fold));
    const needStates = cfg.needStates || {};
    const FEELINGS = new Set(['hungry', 'starving', 'famished', 'thirsty', 'sleepy', 'tired']);

    const nativeMatchers = [];
    const latinMatchers = [];
    function addNative(english, words) {
        const nat = uniq(words.filter(w => !isLatinEntry(w)).map(nfc)).sort((a, b) => b.length - a.length);
        if (nat.length) nativeMatchers.push([new RegExp(nat.map(escRe).join('|'), 'g'), english]);
    }
    Object.keys(cfg.brandWords || {}).forEach(en => addNative(en, cfg.brandWords[en]));
    Object.keys(cfg.categoryWords || {}).forEach(en => {
        const words = cfg.categoryWords[en];
        addNative(en, words);
        const lat = uniq(words.filter(isLatinEntry).map(fold)).filter(w => !passthrough.has(w))
            .sort((a, b) => b.length - a.length);
        if (lat.length) {
            latinMatchers.push([new RegExp('(?<![a-z0-9])(?:' + lat.map(escRe).join('|') + ')(?![a-z0-9])', 'g'), en]);
        }
    });

    const mishearMulti = [];
    const mishearSingle = {};
    Object.keys(cfg.mishearings || {}).forEach(k => {
        const key = fold(k);
        if (key.indexOf(' ') >= 0) mishearMulti.push([key, cfg.mishearings[k]]);
        else mishearSingle[key] = cfg.mishearings[k];
    });
    mishearMulti.sort((a, b) => b[0].length - a[0].length);
    const contextOnly = new Set(['by', 'bye']);

    function stripPunct(v) {
        return String(v).replace(/[^\p{L}\p{M}\p{N}&]+/gu, ' ').replace(/\s+/g, ' ').trim();
    }
    const phrases = uniq((cfg.fillerPhrases || []).map(p => stripPunct(fold(p))))
        .sort((a, b) => (b.split(' ').length - a.split(' ').length) || (b.length - a.length));

    function translate(text) {
        let v = fold(text);
        nativeMatchers.forEach(([rx, en]) => { v = v.replace(rx, ' ' + en + ' '); });
        latinMatchers.forEach(([rx, en]) => { v = v.replace(rx, ' ' + en + ' '); });
        return v.replace(/\s+/g, ' ').trim();
    }

    function cleanSpoken(text) {
        let v = fold(text).replace(/[.!?,;:"\u201c\u201d\u2018\u2019\u061f\u3002\u3001]+/g, ' ').replace(/\s+/g, ' ').trim();
        mishearMulti.forEach(([src, dst]) => {
            v = v.replace(new RegExp('(?<![a-z0-9&])' + escRe(src) + '(?![a-z0-9&])', 'g'), dst);
        });
        const words = v ? v.split(' ') : [];
        const out = words.map((w, i) => {
            if (contextOnly.has(w)) {
                const next = words[i + 1];
                return (next && ['coffee', 'shoes', 'food', 'clothes'].indexOf(next) >= 0) ? 'buy' : w;
            }
            return Object.prototype.hasOwnProperty.call(mishearSingle, w) ? mishearSingle[w] : w;
        });
        return out.join(' ');
    }

    function extract(text) {
        const raw = String(text == null ? '' : text).trim();
        if (!raw) return '';
        const value = translate(cleanSpoken(raw));
        let padded = ' ' + stripPunct(value) + ' ';
        phrases.forEach(p => {
            const key = ' ' + p + ' ';
            while (padded.indexOf(key) >= 0) padded = padded.split(key).join(' ');
        });
        const tokens = padded.split(' ').filter(Boolean);
        const kept = tokens.filter(t => !fillerWords.has(t));
        let mapped = [];
        kept.forEach(t => {
            if (FEELINGS.has(t) && needStates[t]) mapped = mapped.concat(needStates[t].split(' '));
            else mapped.push(t);
        });
        const latin = mapped.filter(isLatinToken);
        if (latin.length && latin.length !== mapped.length) mapped = latin;
        const specific = mapped.filter(t => !softFillers.has(t));
        const result = specific.length ? specific : mapped;
        if (!result.length) return stripPunct(fold(raw));
        return uniq(result).join(' ').trim();
    }

    const scriptLangs = (cfg.scriptLangs || []).map(([code, label, pat]) => [code, label, new RegExp(pat, 'g')]);
    const latinMarkers = {};
    Object.keys(cfg.latinMarkers || {}).forEach(code => { latinMarkers[code] = new Set(cfg.latinMarkers[code].map(fold)); });

    function detectLanguage(text) {
        const v = fold(text);
        if (!v.trim()) return '';
        const counts = {};
        scriptLangs.forEach(([code, , rx]) => {
            const m = v.match(rx);
            if (m) counts[code] = m.length;
        });
        if (counts['ja-JP']) return 'ja-JP';
        const codes = Object.keys(counts);
        if (codes.length) return codes.sort((a, b) => counts[b] - counts[a])[0];
        const words = new Set(v.replace(/[^a-z ]+/g, ' ').split(' ').filter(Boolean));
        let best = '', bestN = 0;
        Object.keys(latinMarkers).forEach(code => {
            let n = 0;
            latinMarkers[code].forEach(m => { if (words.has(m)) n++; });
            if (n > bestN) { best = code; bestN = n; }
        });
        return bestN >= 1 ? best : 'en-GB';
    }

    function langLabel(code) {
        if (!code) return '';
        return (cfg.langLabels || {})[code] || code;
    }

    function ui(code) {
        const primary = String(code || 'en').split('-')[0].toLowerCase();
        const table = cfg.ui || {};
        return Object.assign({}, table.en || {}, table[primary] || {});
    }

    // ---- fuzzy correction against the site's own vocabulary (for faint / far speech) ----
    function lev(a, b) {
        const m = a.length, n = b.length;
        let prev = Array.from({ length: n + 1 }, (_, j) => j);
        for (let i = 1; i <= m; i++) {
            const cur = [i];
            for (let j = 1; j <= n; j++) {
                cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
            }
            prev = cur;
        }
        return prev[n];
    }

    function phonetic(word) {
        let w = fold(word).replace(/[^a-z]/g, '');
        if (!w) return '';
        w = w.replace(/ph/g, 'f').replace(/ck/g, 'k').replace(/gh/g, '').replace(/c(?=[eiy])/g, 's')
            .replace(/c/g, 'k').replace(/q/g, 'k').replace(/x/g, 'ks').replace(/z/g, 's').replace(/w/g, 'v');
        const first = w[0];
        const rest = w.slice(1).replace(/[aeiouyh]/g, '');
        return (first + rest).replace(/(.)\1+/g, '$1');
    }

    function makeCorrector(vocabWords) {
        const vocab = uniq(vocabWords.map(fold).filter(w => /^[a-z]{4,}$/.test(w)));
        const vocabSet = new Set(vocab);
        const byPhon = {};
        vocab.forEach(w => { const k = phonetic(w); if (k.length >= 2) (byPhon[k] = byPhon[k] || []).push(w); });
        function correctToken(tok) {
            if (tok.length < 4 || !/^[a-z]+$/.test(tok) || vocabSet.has(tok) || fillerWords.has(tok)) return tok;
            let best = tok, bestSim = 0;
            for (const w of vocab) {
                if (Math.abs(w.length - tok.length) > 2) continue;
                const sim = 1 - lev(tok, w) / Math.max(tok.length, w.length);
                if (sim > bestSim) { bestSim = sim; best = w; }
            }
            if (bestSim >= (tok.length >= 6 ? 0.72 : 0.78)) return best;
            const hit = byPhon[phonetic(tok)];
            if (hit && hit.length === 1) return hit[0];  // same sound-alike key (k/c, f/ph ...)
            return tok;
        }
        return {
            correctToken,
            isKnown: tok => vocabSet.has(tok),
            correct(query) {
                const toks = String(query || '').split(' ').filter(Boolean);
                const fixed = toks.map(correctToken);
                return { text: fixed.join(' '), changed: fixed.some((t, i) => t !== toks[i]) };
            }
        };
    }

    return { fold, translate, cleanSpoken, extract, detectLanguage, langLabel, ui, lev, phonetic, makeCorrector };
}

if (typeof module !== 'undefined' && module.exports) module.exports = { createVoiceNLU };
