// Progressive enhancement only: every page works without this file.
(function () {
  "use strict";

  // Ask before destructive form submissions.
  document.addEventListener("submit", function (event) {
    var message = event.target.getAttribute && event.target.getAttribute("data-confirm");
    if (message && !window.confirm(message)) {
      event.preventDefault();
    }
  });

  function formatClock(seconds) {
    var hours = Math.floor(seconds / 3600);
    var minutes = Math.floor((seconds % 3600) / 60);
    var rest = String(seconds % 60).padStart(2, "0");
    return hours ? hours + ":" + String(minutes).padStart(2, "0") + ":" + rest : minutes + ":" + rest;
  }

  function beep() {
    var AudioContext = window.AudioContext || window.webkitAudioContext;
    if (!AudioContext) {
      return;
    }
    try {
      var context = new AudioContext();
      [0, 0.35, 0.7].forEach(function (offset) {
        var oscillator = context.createOscillator();
        var gain = context.createGain();
        oscillator.frequency.value = 880;
        gain.gain.value = 0.2;
        oscillator.connect(gain);
        gain.connect(context.destination);
        oscillator.start(context.currentTime + offset);
        oscillator.stop(context.currentTime + offset + 0.2);
      });
    } catch (error) {
      // Sound is a nicety; the visual state still changes.
    }
  }

  // Timers count against the wall clock, so they stay right when the tab is in the background.
  function setUpTimer(element) {
    var total = parseInt(element.getAttribute("data-timer"), 10);
    var display = element.querySelector("[data-timer-display]");
    var status = element.querySelector("[data-timer-status]");
    var startButton = element.querySelector("[data-timer-start]");
    var pauseButton = element.querySelector("[data-timer-pause]");
    var resetButton = element.querySelector("[data-timer-reset]");
    var remaining = total;
    var endsAt = null;
    var interval = null;

    function show() {
      display.textContent = formatClock(Math.max(0, Math.ceil(remaining)));
    }

    function stop() {
      window.clearInterval(interval);
      interval = null;
      endsAt = null;
      startButton.hidden = false;
      pauseButton.hidden = true;
    }

    function tick() {
      remaining = (endsAt - Date.now()) / 1000;
      if (remaining <= 0) {
        remaining = 0;
        stop();
        element.classList.add("is-done");
        status.textContent = "Time is up";
        startButton.hidden = true;
        beep();
      }
      show();
    }

    startButton.addEventListener("click", function () {
      endsAt = Date.now() + remaining * 1000;
      interval = window.setInterval(tick, 250);
      startButton.hidden = true;
      pauseButton.hidden = false;
      status.textContent = "Running";
    });
    pauseButton.addEventListener("click", function () {
      remaining = Math.max(0, (endsAt - Date.now()) / 1000);
      stop();
      startButton.textContent = "Resume";
      status.textContent = "Paused";
      show();
    });
    resetButton.addEventListener("click", function () {
      stop();
      remaining = total;
      element.classList.remove("is-done");
      startButton.textContent = "Start";
      status.textContent = "";
      show();
    });
    show();
  }

  // Cooking mode: one step at a time. Timers keep running while you move between steps.
  function setUpCookingMode(root) {
    var steps = Array.prototype.slice.call(root.querySelectorAll("[data-cook-step]"));
    var progress = root.querySelector("[data-cook-progress]");
    var previous = root.querySelector("[data-cook-previous]");
    var next = root.querySelector("[data-cook-next]");
    var current = 0;

    function show(index) {
      current = Math.min(Math.max(index, 0), steps.length - 1);
      steps.forEach(function (step, position) {
        step.hidden = position !== current;
      });
      progress.textContent = "Step " + (current + 1) + " of " + steps.length;
      previous.disabled = current === 0;
      next.disabled = current === steps.length - 1;
    }

    previous.addEventListener("click", function () {
      show(current - 1);
    });
    next.addEventListener("click", function () {
      show(current + 1);
    });
    document.addEventListener("keydown", function (event) {
      if (event.target.closest("input, textarea, select")) {
        return;
      }
      if (event.key === "ArrowRight") {
        show(current + 1);
      } else if (event.key === "ArrowLeft") {
        show(current - 1);
      }
    });
    Array.prototype.forEach.call(root.querySelectorAll("[data-timer]"), setUpTimer);
    if (steps.length) {
      show(0);
    }

    // Keep the screen awake while cooking, where the browser allows it.
    if (navigator.wakeLock) {
      var requestLock = function () {
        navigator.wakeLock.request("screen").catch(function () {});
      };
      requestLock();
      document.addEventListener("visibilitychange", function () {
        if (document.visibilityState === "visible") {
          requestLock();
        }
      });
    }
  }

  // Show stored UTC timestamps in the reader's own time zone.
  function localiseTimes(scope) {
    Array.prototype.forEach.call(scope.querySelectorAll("time[datetime]"), function (element) {
      var date = new Date(element.getAttribute("datetime"));
      if (!isNaN(date)) {
        element.textContent = date.toLocaleString();
      }
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    var cook = document.querySelector("[data-cook]");
    if (cook) {
      setUpCookingMode(cook);
    }
    localiseTimes(document);
  });
})();
