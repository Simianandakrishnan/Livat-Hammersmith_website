"use client";

import { FormEvent, KeyboardEvent, useEffect, useRef, useState } from "react";
import { listings } from "@/lib/catalog";
import {
  autocompleteData,
  normalSearch,
  smartSearch,
  type SearchPage,
  type SearchResponse,
} from "@/lib/search";

type SmartResults = {
  note: string;
  results: SearchPage[];
};

type SpeechRecognitionAlternativeLike = {
  transcript: string;
};

type SpeechRecognitionResultLike = {
  isFinal: boolean;
  0: SpeechRecognitionAlternativeLike;
};

type SpeechRecognitionEventLike = {
  resultIndex: number;
  results: ArrayLike<SpeechRecognitionResultLike>;
};

type SpeechRecognitionErrorEventLike = {
  error: string;
};

type SpeechRecognitionInstance = {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  maxAlternatives: number;
  onstart: (() => void) | null;
  onresult: ((event: SpeechRecognitionEventLike) => void) | null;
  onerror: ((event: SpeechRecognitionErrorEventLike) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
};

type SpeechRecognitionConstructor = new () => SpeechRecognitionInstance;

type SpeechWindow = Window & {
  SpeechRecognition?: SpeechRecognitionConstructor;
  webkitSpeechRecognition?: SpeechRecognitionConstructor;
};

const VOICE_LANGUAGES = [
  { code: "en-GB", label: "English (UK)" },
  { code: "ar-SA", label: "Arabic" },
  { code: "bn-BD", label: "Bengali" },
  { code: "fr-FR", label: "French" },
  { code: "de-DE", label: "German" },
  { code: "hi-IN", label: "Hindi" },
  { code: "it-IT", label: "Italian" },
  { code: "ja-JP", label: "Japanese" },
  { code: "kn-IN", label: "Kannada" },
  { code: "ko-KR", label: "Korean" },
  { code: "ml-IN", label: "Malayalam" },
  { code: "nl-NL", label: "Dutch" },
  { code: "pl-PL", label: "Polish" },
  { code: "pt-PT", label: "Portuguese" },
  { code: "ro-RO", label: "Romanian" },
  { code: "ru-RU", label: "Russian" },
  { code: "es-ES", label: "Spanish" },
  { code: "ta-IN", label: "Tamil" },
  { code: "te-IN", label: "Telugu" },
  { code: "tr-TR", label: "Turkish" },
  { code: "ur-PK", label: "Urdu" },
  { code: "zh-CN", label: "Chinese" },
];

export default function Header() {
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [suggestions, setSuggestions] = useState<SearchPage[]>([]);
  const [activeSuggestion, setActiveSuggestion] = useState(-1);
  const [searchResults, setSearchResults] = useState<SearchResponse | null>(null);
  const [smartResults, setSmartResults] = useState<SmartResults | null>(null);
  const [greeting, setGreeting] = useState({ word: "BRIGHT", day: "TODAY" });
  const [isHeaderVisible, setIsHeaderVisible] = useState(true);
  const [isListening, setIsListening] = useState(false);
  const [voiceError, setVoiceError] = useState<string | null>(null);
  const [voiceLanguage, setVoiceLanguage] = useState("en-GB");
  const recognitionRef = useRef<SpeechRecognitionInstance | null>(null);

  useEffect(() => {
    return () => {
      recognitionRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    let lastScrollY = window.scrollY;

    const handleScroll = () => {
      const currentScrollY = window.scrollY;

      // Always visible when at or near the very top of the page
      if (currentScrollY <= 40) {
        setIsHeaderVisible(true);
        lastScrollY = currentScrollY;
        return;
      }

      // Scrolling down -> moves up and becomes invisible
      if (currentScrollY > lastScrollY && currentScrollY > 60) {
        setIsHeaderVisible(false);
      } else if (currentScrollY < lastScrollY) {
        // Scrolling upwards: keep invisible while scrolling upwards (only visible at top)
        // If you ever want it to appear when scrolling upwards, set revealOnScrollUp = true
        const revealOnScrollUp = false;
        if (revealOnScrollUp && Math.abs(currentScrollY - lastScrollY) > 8) {
          setIsHeaderVisible(true);
        } else if (!revealOnScrollUp) {
          setIsHeaderVisible(false);
        }
      }

      lastScrollY = currentScrollY;
    };

    window.addEventListener("scroll", handleScroll, { passive: true });
    return () => window.removeEventListener("scroll", handleScroll);
  }, []);

  useEffect(() => {
    const now = new Date();
    const dayIndex = now.getDay(); // 0 is Sunday, 1 is Monday, etc.
    const weekday = new Intl.DateTimeFormat("en-GB", { weekday: "long" }).format(now).toUpperCase();

    // Distinct positive greeting words for each day of the week
    const DAY_GREETINGS: Record<number, string> = {
      0: "SUNNY",      // Sunday
      1: "BRIGHT",     // Monday
      2: "TERRIFIC",   // Tuesday
      3: "WONDERFUL",  // Wednesday
      4: "Joyful",   // Thursday
      5: "FABULOUS",   // Friday
      6: "SUPER",      // Saturday
    };

    setGreeting({
      word: DAY_GREETINGS[dayIndex] || "JOYFUL",
      day: weekday,
    });
  }, []);

  useEffect(() => {
    const trimmed = query.trim();
    setActiveSuggestion(-1);
    setSuggestions(open && trimmed ? autocompleteData(listings, trimmed) : []);
  }, [open, query]);

  function runSearch(value: string, smart = false) {
    const trimmed = value.trim();
    if (!trimmed) return;
    setQuery(trimmed);
    setOpen(false);
    setMenuOpen(false);
    setSearchResults(null);
    setSmartResults(null);
    if (smart) {
      const result = smartSearch(listings, trimmed);
      setSmartResults(result);
      window.dispatchEvent(new CustomEvent("livat-search", {
        detail: { mode: "smart", query: trimmed, note: result.note, results: result.results },
      }));
    } else {
      const result = normalSearch(listings, trimmed);
      setSearchResults(result);
      window.dispatchEvent(new CustomEvent("livat-search", {
        detail: { mode: "search", query: trimmed, note: null, results: result.results },
      }));
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    runSearch(query);
  }

  function toggleVoiceSearch() {
    setVoiceError(null);

    if (isListening) {
      recognitionRef.current?.stop();
      setIsListening(false);
      return;
    }

    const speechWindow = window as SpeechWindow;
    const SpeechRecognitionApi =
      speechWindow.SpeechRecognition || speechWindow.webkitSpeechRecognition;

    if (!SpeechRecognitionApi) {
      setVoiceError("Voice search is not supported in this browser. Try Chrome or Edge.");
      return;
    }

    try {
      const recognition = new SpeechRecognitionApi();
      recognition.lang = voiceLanguage;
      recognition.interimResults = true;
      recognition.continuous = false;
      recognition.maxAlternatives = 1;

      recognition.onstart = () => {
        setIsListening(true);
        setOpen(true);
      };

      recognition.onresult = (event: SpeechRecognitionEventLike) => {
        let transcript = "";
        let isFinal = false;

        for (let i = 0; i < event.results.length; i += 1) {
          const result = event.results[i];
          transcript += result[0]?.transcript ?? "";
          if (result.isFinal) {
            isFinal = true;
          }
        }

        const cleaned = transcript.replace(/[.,!?]+$/g, "").trim();
        if (cleaned) {
          setQuery(cleaned);
          setOpen(true);
        }

        if (isFinal && cleaned) {
          setIsListening(false);
          runSearch(cleaned, true);
        }
      };

      recognition.onerror = (event: SpeechRecognitionErrorEventLike) => {
        setIsListening(false);
        if (event.error === "not-allowed" || event.error === "service-not-allowed") {
          setVoiceError("Microphone access denied. Please allow mic permission.");
        } else if (event.error === "no-speech") {
          setVoiceError("No speech detected. Please tap the mic and try again.");
        } else if (event.error !== "aborted") {
          setVoiceError("Could not recognize speech. Please try again.");
        }
      };

      recognition.onend = () => {
        setIsListening(false);
      };

      recognitionRef.current = recognition;
      recognition.start();
    } catch {
      setIsListening(false);
      setVoiceError("Unable to start voice search. Please check your microphone.");
    }
  }

  function handleKey(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === "Escape") {
      setOpen(false);
      setActiveSuggestion(-1);
    } else if (event.key === "ArrowDown" && suggestions.length) {
      event.preventDefault();
      setActiveSuggestion((current) =>
        current >= suggestions.length - 1 ? 0 : current + 1,
      );
    } else if (event.key === "ArrowUp" && suggestions.length) {
      event.preventDefault();
      setActiveSuggestion((current) =>
        current <= 0 ? suggestions.length - 1 : current - 1,
      );
    } else if (event.key === "Enter" && activeSuggestion >= 0) {
      event.preventDefault();
      runSearch(suggestions[activeSuggestion].title);
    }
  }

  const navItems = [
    ["Home", "#top"],
    ["Shops", "#shops"],
    ["Food & Drink", "#food"],
    ["Services", "#services"],
    ["Offers & Events", "#offers"],
    ["What's On", "#whats-on"],
  ];

  const visibleResults = smartResults?.results ?? searchResults?.results ?? [];
  const isVisible = isHeaderVisible || menuOpen || open || isListening;

  return (
    <header
      id="top"
      className={`sticky top-0 z-50 border-b border-livat-purple/10 bg-gradient-to-r from-livat-cream/98 via-white/95 to-livat-cream/98 backdrop-blur-xl shadow-[0_1px_12px_rgba(48,43,104,0.06)] transition-all duration-300 ease-in-out ${isVisible
          ? "translate-y-0 opacity-100"
          : "-translate-y-full opacity-0 pointer-events-none"
        }`}
    >
      <div className="relative mx-auto flex max-w-[1440px] items-center gap-5 px-5 py-3 lg:px-8">
        <div className="greeting-badge-wrapper hidden md:flex">
          <div className="greeting-badge" aria-live="polite">
            <span className="greeting-sparkle">
              <svg width="14" height="14" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
                <path d="M8 0.8 9.7 6.3 15.2 8l-5.5 1.7L8 15.2l-1.7-5.5L.8 8l5.5-1.7L8 .8Z" />
              </svg>
            </span>
            <span className="greeting-text-prefix">{greeting.word}</span>
            <span className="greeting-text-day">{greeting.day}</span>
          </div>
        </div>
        <nav className="hidden flex-1 items-center justify-center gap-5 xl:flex" aria-label="Primary navigation">
          {navItems.map(([label, href]) => (
            <a
              className="text-[13px] font-semibold text-livat-ink/75 transition hover:text-livat-purple"
              href={href}
              key={label}
            >
              {label}
            </a>
          ))}
        </nav>

        <div className="relative ml-auto w-full max-w-[350px]">
          <form
            className="flex h-12 items-center rounded-full border-2 border-livat-purple/25 bg-gradient-to-r from-[#ede8fa] to-[#e4dff8] px-4 shadow-[0_2px_8px_rgba(48,43,104,0.1)] transition-all duration-300 focus-within:border-livat-purple/50 focus-within:ring-2 focus-within:ring-livat-purple/20 focus-within:shadow-[0_0_20px_rgba(74,63,159,0.15)]"
            onSubmit={submit}
            role="search"
          >
            <svg className="mr-2 h-5 w-5 text-livat-purple/55" viewBox="0 0 24 24" fill="none" aria-hidden="true">
              <circle cx="11" cy="11" r="6" stroke="currentColor" strokeWidth="2" />
              <path d="m16 16 4 4" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
            </svg>
            <input
              aria-label="Search Livat Hammersmith"
              aria-autocomplete="list"
              aria-controls={open ? "header-search-suggestions" : undefined}
              aria-activedescendant={
                activeSuggestion >= 0 ? `header-suggestion-${activeSuggestion}` : undefined
              }
              autoComplete="off"
              className="min-w-0 flex-1 border-0 bg-transparent text-sm text-livat-ink outline-none placeholder:text-livat-ink/45"
              onChange={(event) => {
                setQuery(event.target.value);
                setVoiceError(null);
                setOpen(true);
              }}
              onFocus={() => setOpen(true)}
              onKeyDown={handleKey}
              placeholder={isListening ? "Listening... speak now" : "Search shops, food..."}
              value={query}
            />
            <button
              aria-label={isListening ? "Stop voice search" : "Voice search"}
              aria-pressed={isListening}
              className={`ml-2 flex h-8 w-8 shrink-0 items-center justify-center rounded-full transition-all duration-200 ${
                isListening
                  ? "animate-pulse bg-livat-coral text-white shadow-[0_0_12px_rgba(255,107,107,0.65)]"
                  : "text-livat-purple/75 hover:bg-livat-purple/10 hover:text-livat-purple"
              }`}
              onClick={toggleVoiceSearch}
              title={isListening ? "Listening... Click to stop" : "Search by voice (Speech-to-Text)"}
              type="button"
            >
              <svg className="h-4 w-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z" />
                <path d="M19 10v2a7 7 0 0 1-14 0v-2" />
                <line x1="12" x2="12" y1="19" y2="22" />
              </svg>
            </button>
          </form>

          <div className="mt-1 flex items-center justify-end gap-2">
            <label className="text-[11px] font-medium text-livat-ink/60" htmlFor="voice-search-language">
              Voice language
            </label>
            <select
              className="max-w-[170px] rounded-lg border border-livat-purple/15 bg-white px-2 py-1 text-xs text-livat-ink outline-none focus:border-livat-purple/50 focus:ring-2 focus:ring-livat-purple/15 disabled:opacity-60"
              disabled={isListening}
              id="voice-search-language"
              onChange={(event) => setVoiceLanguage(event.target.value)}
              value={voiceLanguage}
            >
              {VOICE_LANGUAGES.map((language) => (
                <option key={language.code} value={language.code}>
                  {language.label}
                </option>
              ))}
            </select>
          </div>

          {(isListening || voiceError) && !(open && query.trim()) && (
            <div
              className={`absolute right-0 top-[calc(100%+8px)] z-50 flex w-full min-w-[280px] items-center justify-between rounded-2xl px-4 py-2.5 text-xs font-semibold shadow-card ${
                isListening
                  ? "bg-livat-purple text-white"
                  : "border border-livat-coral/30 bg-[#fff3f3] text-[#b42318]"
              }`}
              role="status"
              aria-live="polite"
            >
              <span>
                {isListening ? "Listening... say a shop, food, or product" : voiceError}
              </span>
              {voiceError && (
                <button
                  aria-label="Dismiss voice message"
                  className="ml-2 font-bold hover:opacity-75"
                  onClick={() => setVoiceError(null)}
                  type="button"
                >
                  ×
                </button>
              )}
            </div>
          )}

          {open && query.trim() && (
            <div
              className="absolute right-0 top-[calc(100%+8px)] w-full min-w-[300px] rounded-2xl border border-livat-purple/10 bg-white p-2 shadow-card"
              id="header-search-suggestions"
              role="listbox"
            >
              {isListening && (
                <div
                  className="mb-1.5 flex items-center gap-2 rounded-xl bg-livat-purple/10 px-3 py-2 text-xs font-semibold text-livat-purple"
                  role="status"
                  aria-live="polite"
                >
                  <span className="h-2 w-2 animate-ping rounded-full bg-livat-coral" aria-hidden="true" />
                  <span>Listening... speak to refine search</span>
                </div>
              )}
              {suggestions.length ? (
                suggestions.slice(0, 7).map((item, index) => (
                  <button
                    className={`flex w-full items-center justify-between rounded-xl px-3 py-3 text-left text-sm transition ${activeSuggestion === index ? "bg-livat-purple/8" : "hover:bg-livat-purple/5"
                      }`}
                    id={`header-suggestion-${index}`}
                    key={item.url}
                    onClick={() => runSearch(item.title)}
                    role="option"
                    aria-selected={activeSuggestion === index}
                    type="button"
                  >
                    <span className="font-semibold text-livat-ink">{item.title}</span>
                    <span className="ml-3 text-xs text-livat-ink/50">{item.category}</span>
                  </button>
                ))
              ) : (
                <div className="px-3 py-3 text-center">
                  <p className="text-sm font-semibold text-livat-ink/75">No direct store matches</p>
                  <p className="mt-0.5 text-xs text-livat-ink/50">Click Smart Search below to match categories or intent.</p>
                </div>
              )}
              <button
                className="mt-1 flex w-full items-center justify-between rounded-xl bg-livat-purple px-4 py-3 text-left text-sm text-white"
                onClick={() => runSearch(query, true)}
                type="button"
              >
                <span><strong>Smart Search</strong> for “{query.trim()}”</span>
                <span aria-hidden="true">→</span>
              </button>
            </div>
          )}
        </div>

        <button
          aria-expanded={menuOpen}
          aria-label="Toggle navigation"
          className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full border border-livat-purple/10 text-livat-purple xl:hidden"
          onClick={() => setMenuOpen((current) => !current)}
          type="button"
        >
          <span className="text-xl" aria-hidden="true">{menuOpen ? "×" : "☰"}</span>
        </button>
      </div>

      {menuOpen && (
        <nav className="border-t border-livat-purple/10 bg-white px-5 py-4 xl:hidden" aria-label="Mobile navigation">
          <div className="mx-auto grid max-w-[1440px] grid-cols-2 gap-2">
            {navItems.map(([label, href]) => (
              <a
                className="rounded-xl px-3 py-3 text-sm font-semibold text-livat-ink hover:bg-livat-purple/5"
                href={href}
                key={label}
                onClick={() => setMenuOpen(false)}
              >
                {label}
              </a>
            ))}
          </div>
        </nav>
      )}

      {(searchResults || smartResults) && (
        <div className="border-t border-livat-purple/10 bg-white">
          <div className="mx-auto flex max-w-[1440px] items-center justify-between gap-4 px-5 py-3 lg:px-8">
            <p className="text-sm text-livat-ink/65">
              {smartResults ? smartResults.note : `${visibleResults.length} result${visibleResults.length === 1 ? "" : "s"} for “${query}”`}
            </p>
            <button
              className="text-sm font-bold text-livat-purple"
              onClick={() => {
                setSearchResults(null);
                setSmartResults(null);
              }}
              type="button"
            >
              Clear
            </button>
          </div>
        </div>
      )}
    </header>
  );
}
