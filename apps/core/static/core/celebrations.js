(() => {
    const root = document.documentElement;
    const greeting = document.querySelector('[data-season-greeting]');
    const greetings = {
        natal: 'Selamat Natal',
        imlek: 'Selamat Tahun Baru Imlek',
        ramadan: 'Selamat menunaikan ibadah puasa',
        lebaran: 'Selamat Idulfitri',
    };

    function calendarDay(now, calendar) {
        const formatter = new Intl.DateTimeFormat('en', {
            calendar, timeZone: 'Asia/Jakarta', month: 'numeric', day: 'numeric',
        });
        if (formatter.resolvedOptions().calendar !== calendar) return {};
        return Object.fromEntries(formatter.formatToParts(now).map(({type, value}) => [type, Number(value)]));
    }

    // Indonesian calendar boundaries (SKB / Kemenag) override browser estimates.
    // Update Ramadan and Syawal if the sidang isbat changes the published dates.
    const indonesia = {
        2026: {imlek: '02-17', ramadan: '02-19', syawal: '03-21', zulkaidah: '04-19'},
        2027: {imlek: '02-06', ramadan: '02-08', syawal: '03-10', zulkaidah: '04-08'},
    };

    function seasonAt(now) {
        // Use the same day for everyone, including devices outside WIB.
        const jakarta = new Date(now.getTime() + 7 * 3600000);
        if (jakarta.getUTCMonth() === 11) return 'natal';
        const local = indonesia[jakarta.getUTCFullYear()];
        if (local) {
            const day = jakarta.toISOString().slice(5, 10);
            if (day === local.imlek) return 'imlek';
            if (day >= local.ramadan && day < local.syawal) return 'ramadan';
            if (day >= local.syawal && day < local.zulkaidah) return 'lebaran';
            return '';
        }
        if (jakarta.getUTCMonth() < 2) {
            const lunar = calendarDay(now, 'chinese');
            if (lunar.month === 1 && lunar.day === 1) return 'imlek';
        }

        const hijri = calendarDay(now, 'islamic-umalqura');
        if (hijri.month === 9) return 'ramadan';
        if (hijri.month === 10) return 'lebaran';
        return '';
    }

    let timer;
    function refresh() {
        clearTimeout(timer);
        const now = new Date();
        const season = seasonAt(now);
        if ((root.dataset.season || '') !== season) {
            if (season) root.dataset.season = season;
            else delete root.dataset.season;
            if (greeting) greeting.textContent = greetings[season] || '';
            document.dispatchEvent(new Event('labhub:season'));
        }
        const nextMidnight = new Date(now);
        nextMidnight.setUTCHours(17, 0, 0, 0);
        if (nextMidnight <= now) nextMidnight.setUTCDate(nextMidnight.getUTCDate() + 1);
        timer = setTimeout(refresh, nextMidnight - now);
    }
    refresh();
    document.addEventListener('visibilitychange', () => {
        if (!document.hidden) refresh();
    });
})();
