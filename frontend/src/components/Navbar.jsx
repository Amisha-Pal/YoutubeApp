
import { useEffect, useState, useRef } from "react";
import { useNavigate } from "react-router-dom";
import {
  Menu,
  Search,
  Mic,
  Video,
  Bell,
  CircleUserRound,
  Play,
  X,
} from "lucide-react";

import UploadModal from "./UploadModal";
import ProfileMenu from "./ProfileMenu";
import AuthModal from "./AuthModal";
import { WS_BASE_URL } from "../api/config";
import { isLoggedIn } from "../utils/auth";
import NotificationPanel from "./NotificationPanel";
import axiosClient, { refreshAccessToken } from "../api/axiosClient";

export default function Navbar({
  onMenuClick,
  searchQuery: controlledSearchQuery,
  onSearchChange: controlledOnSearchChange,
}) {
  // Pages that don't manage the search text (e.g. Watch) get local state.
  const [localSearchQuery, setLocalSearchQuery] = useState("");
  const isSearchControlled = typeof controlledOnSearchChange === "function";
  const searchQuery = isSearchControlled
    ? controlledSearchQuery ?? ""
    : localSearchQuery;
  const onSearchChange = isSearchControlled
    ? controlledOnSearchChange
    : setLocalSearchQuery;
  const [uploadOpen, setUploadOpen] = useState(false);
  const [authOpen, setAuthOpen] = useState(false);
  const [showSearchHistory, setShowSearchHistory] = useState(false);
  const [profileOpen, setProfileOpen] = useState(false);
  const [notificationsOpen, setNotificationsOpen] = useState(false);
  const [unreadNotificationCount, setUnreadNotificationCount] = useState(0);
  const [notificationSoundEnabled, setNotificationSoundEnabled] = useState(
    () => localStorage.getItem("notificationSoundEnabled") !== "false"
  );
  const [notificationPreferences, setNotificationPreferences] = useState({
    new_video: true,
    new_comment: true,
    new_reply: true,
    new_subscriber: true,
    new_like: true,
    sound_enabled: true,
  });

  const notificationSoundRef = useRef(notificationSoundEnabled);
  const [searchHistory, setSearchHistory] = useState(() => {
    try {
      return JSON.parse(localStorage.getItem("searchHistory") || "[]");
    } catch {
      return [];
    }
  });

  const searchAreaRef = useRef(null);
  const searchInputRef = useRef(null);

  const audioContextRef = useRef(null);

  useEffect(() => {
    let isMounted = true;

    async function fetchNotificationPreferences() {
      try {
        const response = await axiosClient.get(
          "videos/notification-preferences/"
        );

        if (!isMounted) return;

        const preferences = response.data;

        setNotificationPreferences(preferences);

        setNotificationSoundEnabled(preferences.sound_enabled);
        notificationSoundRef.current = preferences.sound_enabled;

        localStorage.setItem(
          "notificationSoundEnabled",
          String(preferences.sound_enabled)
        );
      } catch (error) {
        console.error("Notification preferences error:", error);
      }
    }

    if (isLoggedIn()) {
      fetchNotificationPreferences();
    }

    return () => {
      isMounted = false;
    };
  }, []);

  useEffect(() => {
    const unlockAudio = async () => {
      try {
        const AudioContextClass =
          window.AudioContext || window.webkitAudioContext;

        if (!AudioContextClass) return;

        if (!audioContextRef.current) {
          audioContextRef.current = new AudioContextClass();
        }

        if (audioContextRef.current.state === "suspended") {
          await audioContextRef.current.resume();
        }

      } catch (error) {
        console.error("Audio unlock error:", error);
      }
    };

    window.addEventListener("click", unlockAudio);

    return () => {
      window.removeEventListener("click", unlockAudio);
    };
  }, []);

  function playNotificationSound() {
    try {
      if (!notificationSoundRef.current) return;
      const audioContext = audioContextRef.current;

      if (!audioContext || audioContext.state !== "running") {
        return;
      }

      const oscillator = audioContext.createOscillator();
      const gainNode = audioContext.createGain();

      oscillator.type = "sine";

      oscillator.frequency.setValueAtTime(
        880,
        audioContext.currentTime
      );

      gainNode.gain.setValueAtTime(
        0.0001,
        audioContext.currentTime
      );

      gainNode.gain.exponentialRampToValueAtTime(
        0.15,
        audioContext.currentTime + 0.02
      );

      gainNode.gain.exponentialRampToValueAtTime(
        0.0001,
        audioContext.currentTime + 0.3
      );

      oscillator.connect(gainNode);
      gainNode.connect(audioContext.destination);

      oscillator.start();
      oscillator.stop(audioContext.currentTime + 0.3);

      oscillator.onended = () => {
        oscillator.disconnect();
        gainNode.disconnect();
      };
    } catch (error) {
      console.error("Notification sound error:", error);
    }
  }

  async function handlePreferenceChange(field, value) {
    try {
      const response = await axiosClient.patch(
        "videos/notification-preferences/",
        {
          [field]: value,
        }
      );

      setNotificationPreferences(response.data);

      if (field === "sound_enabled") {
        setNotificationSoundEnabled(value);
        notificationSoundRef.current = value;

        localStorage.setItem(
          "notificationSoundEnabled",
          String(value)
        );
      }
    } catch (error) {
      console.error("Preference update error:", error);
      alert("Notification setting save nahi ho payi.");
    }
  }

  useEffect(() => {
    function handleClickOutside(event) {
      if (
        searchAreaRef.current &&
        !searchAreaRef.current.contains(event.target)
      ) {
        setShowSearchHistory(false);
      }
    }
    document.addEventListener("mousedown", handleClickOutside);
    return () => {
      document.removeEventListener("mousedown", handleClickOutside);
    };
  }, []);

  const navigate = useNavigate();

  useEffect(() => {
    if (!isLoggedIn()) return undefined;

    let isMounted = true;
    let isFetching = false;

    async function fetchUnreadCount() {
      if (!isMounted || document.hidden || isFetching) return;

      isFetching = true;

      try {
        const response = await axiosClient.get(
          "videos/notifications/",
          {
            params: { page_size: 1 },
          }
        );

        if (isMounted) {
          setUnreadNotificationCount(
            response.data.unread_count || 0
          );
        }
      } catch (error) {
        if (isMounted) {
          console.error(
            "Unread notification count error:",
            error
          );
        }
      } finally {
        isFetching = false;
      }
    }

    fetchUnreadCount();

    const intervalId = window.setInterval(
      fetchUnreadCount,
      60000
    );

    function handleVisibilityChange() {
      if (!document.hidden) {
        fetchUnreadCount();
      }
    }

    document.addEventListener(
      "visibilitychange",
      handleVisibilityChange
    );

    return () => {
      isMounted = false;

      window.clearInterval(intervalId);

      document.removeEventListener(
        "visibilitychange",
        handleVisibilityChange
      );
    };
  }, []);

  // Real-time WebSocket Notifications
  useEffect(() => {
    if (!localStorage.getItem("accessToken")) return;

    let socket;
    let reconnectTimer;
    let isMounted = true;
    let retryDelay = 1000;

    function tokenExpiresSoon(token) {
      try {
        const payload = JSON.parse(
          atob(token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/"))
        );
        return !payload.exp || payload.exp * 1000 - Date.now() < 30000;
      } catch {
        return true;
      }
    }

    function scheduleReconnect() {
      if (!isMounted) return;
      reconnectTimer = window.setTimeout(connectWebSocket, retryDelay);
      retryDelay = Math.min(retryDelay * 2, 30000);
    }

    async function connectWebSocket() {
      if (!isMounted) return;

      let token = localStorage.getItem("accessToken");

      if (!token) return;

      // The socket authenticates with the access token, so refresh it first
      // instead of retrying forever with an expired one.
      if (tokenExpiresSoon(token)) {
        try {
          token = await refreshAccessToken();
        } catch {
          if (!localStorage.getItem("refreshToken")) return;
          scheduleReconnect();
          return;
        }
      }

      if (!isMounted) return;

      socket = new WebSocket(
        `${WS_BASE_URL}/ws/notifications/?token=${encodeURIComponent(token)}`
      );

      socket.onopen = () => {
        retryDelay = 1000;
      };

      socket.onmessage = (event) => {
        try {
          const notification = JSON.parse(event.data);

          // Update Navbar badge
          if (!notification.is_read) {
            setUnreadNotificationCount((previous) => previous + 1);
            playNotificationSound();
          }

          // Notify NotificationPanel
          window.dispatchEvent(
            new CustomEvent("app:new-notification", {
              detail: notification,
            })
          );
        } catch (error) {
          console.error("WebSocket message error:", error);
        }
      };

      socket.onclose = scheduleReconnect;
    }

    const initialConnectTimer = window.setTimeout(
      connectWebSocket,
      100
    );

    return () => {
      isMounted = false;
      window.clearTimeout(initialConnectTimer);
      window.clearTimeout(reconnectTimer);
      if (socket) {
        socket.onclose = null;
        socket.close();
      }
    };
  }, []);

  function handleSearch(event) {
    event.preventDefault();
    const query = searchQuery.trim();
    if (!query) return;
    try {
      const savedHistory = JSON.parse(
        localStorage.getItem("searchHistory") || "[]"
      );

      const updatedHistory = [
        query,
        ...savedHistory.filter(
          (item) => item.toLowerCase() !== query.toLowerCase()
        ),
      ].slice(0, 10);

      localStorage.setItem(
        "searchHistory",
        JSON.stringify(updatedHistory)
      );
      setSearchHistory(updatedHistory);
    } catch (error) {
      console.error("Search history save error:", error);
    }

    navigate(`/search?q=${encodeURIComponent(query)}`);
  }

  function clearSearch() {
    onSearchChange("");
    searchInputRef.current?.focus();
  }

  function handleVoiceSearch() {
    const SpeechRecognition =
      window.SpeechRecognition || window.webkitSpeechRecognition;

    if (!SpeechRecognition) {
      alert("Voice search is not supported in this browser.");
      return;
    }

    const recognition = new SpeechRecognition();
    recognition.lang = navigator.language || "en-US";
    recognition.interimResults = false;
    recognition.onresult = (event) => {
      const transcript = event.results?.[0]?.[0]?.transcript?.trim();
      if (transcript) {
        onSearchChange?.(transcript);
        navigate(`/search?q=${encodeURIComponent(transcript)}`);
      }
    };
    recognition.start();
  }

  function toggleNotifications() {
    if (!isLoggedIn()) {
      setAuthOpen(true);
      return;
    }

    setNotificationsOpen((previous) => !previous);
    setProfileOpen(false);
  }

  return (
    <header className="navbar">
      {/* Left Section */}
      <div className="navbar-left">
        <button
          className="icon-button menu-button"
          aria-label="Toggle sidebar"
          onClick={onMenuClick}
          type="button"
        >
          <Menu size={24} />
        </button>

        <a className="youtube-logo" href="/" aria-label="YouTube Home">
          <span className="youtube-logo-icon">
            <Play size={20} fill="white" />
          </span>

          <span className="youtube-logo-text">YouTube</span>
          <sup>IN</sup>
        </a>
      </div>

      {/* Search Section */}
      <div className="navbar-search-area" ref={searchAreaRef}>
        <form className="search-form" onSubmit={handleSearch}>
          <input
            ref={searchInputRef}
            type="search"
            placeholder="Search"
            value={searchQuery}
            onChange={(event) => onSearchChange(event.target.value)}
            onFocus={() => {
              try {
                setSearchHistory(
                  JSON.parse(localStorage.getItem("searchHistory") || "[]")
                );
              } catch {
                setSearchHistory([]);
              }
              setShowSearchHistory(true);
            }}
            aria-label="Search videos"
          />

          {searchQuery && (
            <button
              type="button"
              className="clear-search-button"
              onClick={clearSearch}
              aria-label="Clear search"
            >
              <X size={18} />
            </button>
          )}

          <button
            type="submit"
            className="search-button"
            aria-label="Search"
          >
            <Search size={22} />
          </button>
        </form>

        {showSearchHistory && searchHistory.length > 0 && (
          <div className="search-history-dropdown">
            <div className="search-history-header">
              <span>Recent searches</span>

              <button
                type="button"
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => {
                  localStorage.removeItem("searchHistory");
                  setSearchHistory([]);
                }}
              >
                Clear all
              </button>
            </div>

            {searchHistory.map((item, index) => (
              <div
                className="search-history-item"
                key={`${item}-${index}`}
              >
                <button
                  type="button"
                  className="search-history-query"
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => {
                    onSearchChange(item);
                    setShowSearchHistory(false);
                    navigate(`/search?q=${encodeURIComponent(item)}`);
                  }}
                >
                  <Search size={16} />
                  <span>{item}</span>
                </button>

                <button
                  type="button"
                  className="search-history-delete"
                  aria-label={`Delete ${item}`}
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => {
                    const updatedHistory = searchHistory.filter(
                      (_, itemIndex) => itemIndex !== index
                    );

                    localStorage.setItem(
                      "searchHistory",
                      JSON.stringify(updatedHistory)
                    );

                    setSearchHistory(updatedHistory);
                  }}
                >
                  ×
                </button>
              </div>
            ))}
          </div>
        )}

        <button
          className="icon-button mic-button"
          aria-label="Voice search"
          type="button"
          onClick={handleVoiceSearch}
        >
          <Mic size={21} />
        </button>
      </div>

      {/* Right Section */}
      <div className="navbar-right">
        <button
          className="icon-button create-button"
          type="button"
          aria-label="Create"
          onClick={() => {
            if (!isLoggedIn()) {
              setAuthOpen(true);
              return;
            }
            setUploadOpen(true);
            setNotificationsOpen(false);
            setProfileOpen(false);
          }}
        >
          <Video size={22} />
          <span>Create</span>
        </button>

        <button
          className="icon-button notification-button"
          aria-label="Notifications"
          aria-expanded={notificationsOpen}
          type="button"
          onClick={toggleNotifications}
        >
          <Bell size={22} />
          {unreadNotificationCount > 0 && (
            <span className="notification-badge">
              {unreadNotificationCount > 9 ? "9+" : unreadNotificationCount}
            </span>
          )}
        </button>

        <button
          className="profile-button"
          aria-label="Open profile menu"
          aria-expanded={profileOpen}
          type="button"
          onClick={() => {
            setProfileOpen((previous) => !previous);
            setNotificationsOpen(false);
          }}
        >
          <CircleUserRound size={30} />
        </button>
      </div>

      {/* Modals and Panels */}
      <UploadModal
        isOpen={uploadOpen}
        onClose={() => setUploadOpen(false)}
      />

      <AuthModal isOpen={authOpen} onClose={() => setAuthOpen(false)} />

      <ProfileMenu
        isOpen={profileOpen}
        onClose={() => setProfileOpen(false)}
      />

      <NotificationPanel
        isOpen={notificationsOpen}
        onClose={() => setNotificationsOpen(false)}
        onUnreadCountChange={setUnreadNotificationCount}
        soundEnabled={notificationSoundEnabled}
        onSoundToggle={() =>
          handlePreferenceChange(
            "sound_enabled",
            !notificationSoundEnabled
          )
        }
        preferences={notificationPreferences}
        onPreferenceChange={handlePreferenceChange}
      />
    </header>
  );
}

