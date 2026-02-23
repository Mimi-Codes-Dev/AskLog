function formatLocalDateTimeToMinute(date) {
  const parts = new Intl.DateTimeFormat(undefined, {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).formatToParts(date);

  const partMap = {};
  for (const part of parts) {
    if (part.type !== "literal") {
      partMap[part.type] = part.value;
    }
  }

  return `${partMap.year}-${partMap.month}-${partMap.day} ${partMap.hour}:${partMap.minute}`;
}

function localizeDateTimes() {
  document.querySelectorAll('time[data-localize="datetime"][datetime]').forEach((timeEl) => {
    const datetime = timeEl.getAttribute("datetime");
    if (!datetime) {
      return;
    }

    const date = new Date(datetime);
    if (Number.isNaN(date.getTime())) {
      return;
    }

    timeEl.textContent = formatLocalDateTimeToMinute(date);
    timeEl.setAttribute("title", date.toLocaleString());
  });
}

localizeDateTimes();
