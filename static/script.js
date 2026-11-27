/**
 * script.js - Production Ready Version
 * Полный стек: Игра, Блог, Локализация, Анимации, Mock-данные, Error Handling
 */

(function() {
    'use strict';

    // ========================================================
    // 1. КОНФИГУРАЦИЯ И СОСТОЯНИЕ
    // ========================================================
    const CONFIG = {
        admins: ['admin', 'vera'],
        confettiCount: 24,
        confettiColors: ['#4f46e5', '#818cf8', '#f472b6', '#38bdf8', '#10b981', '#f59e0b']
    };

    const AppState = {
        currentLang: 'ru',
        game: {
            loaded: false,
            score: 0,
            streak: 0,
            correctTotal: 0,
            roundTotal: 0,
            roundScore: 0,
            currentQuestion: null,
            questions: 
        },
        user: {
            name: null,
            isAdmin: false
        },
        blog: {
            posts: ,
            likedPosts: 
        }
    };

    // Элементы DOM (ленивая инициализация)
    const DOM = {};

    // ========================================================
    // 2. ЛОКАЛИЗАЦИЯ (I18N)
    // ========================================================
    const I18N = {
        ru: {
            title: 'Перепроверим',
            nav_home: 'Главная',
            nav_game: 'Игра',
            btn_check: 'Проверить факт',
            game_right: 'Верно! 🎉',
            game_wrong: 'Ошибка 😔',
            game_true: 'Это правда',
            game_myth: 'Это миф',
            blog_empty: 'Постов пока нет. Вера скоро напишет что-то интересное! 💜',
            blog_like: '💜 Нравится',
            streak_msg: 'Серия: {count} верных ответов!',
            no_questions: 'Вопросы временно недоступны. Попробуйте позже.'
        },
        en: {
            title: 'Double Check',
            nav_home: 'Home',
            nav_game: 'Game',
            btn_check: 'Check Fact',
            game_right: 'Correct! 🎉',
            game_wrong: 'Wrong 😔',
            game_true: 'This is true',
            game_myth: 'This is a myth',
            blog_empty: 'No posts yet. Vera will write soon!',
            blog_like: '💜 Like',
            streak_msg: 'Streak: {count} correct answers!',
            no_questions: 'Questions are temporarily unavailable.'
        }
    };

    function T(key, params = {}) {
        let text = I18N[AppState.currentLang][key] || key;
        for (const [param, value] of Object.entries(params)) {
            text = text.replace(`{\${param}}`, value);
        }
        return text;
    }

    function setLanguage(lang) {
        if (!I18N[lang]) return;
        AppState.currentLang = lang;
        localStorage.setItem('veraLang', lang);

        document.querySelectorAll('[data-i18n]').forEach(el => {
            const key = el.getAttribute('data-i18n');
            el.textContent = T(key);
        });

        const langSelect = document.getElementById('langSelect');
        if (langSelect) langSelect.value = lang;

        if (DOM.gameStreakEl && AppState.game.streak > 0) {
            DOM.gameStreakEl.textContent = T('streak_msg', { count: AppState.game.streak });
        }
        
        if (DOM.blogPostsList) renderBlogPosts();
    }

    // ========================================================
    // 3. MOCK ДАННЫЕ (Для работы без сервера)
    // ========================================================
    const MOCK_QUESTIONS = [
        { text: "Вакцины вызывают аутизм", truth: false, explain: "Крупнейшие исследования (более 1.2 млн детей) не нашли никакой связи." },
        { text: "Нельзя мочить место прививки", truth: false, explain: "Вода не влияет на эффективность вакцины. Главное — не тереть место укола." },
        { text: "Чеснок убивает вирусы", truth: false, explain: "Чеснок полезен, но не обладает доказанным противовирусным эффектом против гриппа или ковида." },
        { text: "Антибиотики лечат простуду", truth: false, explain: "Простуда чаще всего вызвана вирусами, а антибиотики работают только против бактерий." },
        { text: "От сладкого портятся зубы", truth: true, explain: "Бактерии во рту питаются сахаром и выделяют кислоту, разрушающую эмаль." }
    ];

    const MOCK_POSTS = [
        { row_index: 1, title: "Почему важно пить воду?", content: "Вода участвует во всех процессах организма. Без неё мы не можем жить больше 3 дней.", date: "2023-10-01", author: "Vera", likes: 15 },
        { row_index: 2, title: "Миф: Кофе обезвоживает", content: "Кофеин имеет легкий мочегонный эффект, но жидкость из кофе всё равно учитывается в дневном балансе.", date: "2023-10-05", author: "Admin", likes: 8 }
    ];

    // ========================================================
    // 4. ИНИЦИАЛИЗАЦИЯ DOM
    // ========================================================
    function initDOM() {
        const ids = [
            'gameStatement', 'gameFeedback', 'gameVerdict', 'gameExplain',
            'gameScore', 'gameStreak', 'btnMyth', 'btnTruth', 'btnNext',
            'veraImg', 'veraText', 'veraContainer',
            'blogPostsList', 'blogAdminForm', 'blogPostTitle', 'blogPostContent', 'blogPostStatus',
            'pbRating', 'pbBestPlayer', 'pbMythOfDay', 'pbGameMisses', 'platformBar',
            'themeBtn', 'langSelect'
        ];
        ids.forEach(id => DOM[id] = document.getElementById(id));
    }

    // ========================================================
    // 5. МАСКОТ "ВЕРА" (Контроллер)
    // ========================================================
    const MascotController = {
        phrases: {
            greeting: { ru: 'Привет! Готова проверить факты!', en: 'Hi! Ready to check facts!' },
            true: { ru: 'Ура, это правда!', en: 'Yay, it\'s true!' },
            myth: { ru: 'Осторожно, это миф!', en: 'Warning, this is a myth!' },
            neutral: { ru: 'Думаю... 🤔', en: 'Thinking... 🤔' }
        },
        images: {
            greeting: 'vera_hello.png',
            true: 'vera_true.png',
            myth: 'vera_false.png'
        },
        
        react(verdict) {
            if (!DOM.veraImg || !DOM.veraText) return;

            let imgSrc = this.images.greeting;
            let phrase = this.phrases.greeting[AppState.currentLang];
            let moodClass = 'mood-neutral';

            if (verdict === 'true') {
                imgSrc = this.images.true;
                phrase = this.phrases.true[AppState.currentLang];
                moodClass = 'mood-true';
            } else if (verdict === 'myth') {
                imgSrc = this.images.myth;
                phrase = this.phrases.myth[AppState.currentLang];
                moodClass = 'mood-false';
            }

            DOM.veraImg.src = imgSrc;
            DOM.veraText.textContent = phrase;
            if (DOM.veraContainer) {
                DOM.veraContainer.className = DOM.veraContainer.className.replace(/mood-\w+/, moodClass);
            }
        }
    };

    // ========================================================
    // 6. ИГРОВАЯ ЛОГИКА
    // ========================================================

    function loadQuestions() {
        // Попытка загрузить с сервера
        fetch('/api/questions')
            .then(r => r.json())
            .then(data => {
                AppState.game.questions = data.questions || MOCK_QUESTIONS;
                AppState.game.loaded = true;
                nextQuestion();
            })
            .catch(e => {
                console.warn('Using mock questions:', e);
                AppState.game.questions = MOCK_QUESTIONS;
                AppState.game.loaded = true;
                nextQuestion();
            });
    }

    function nextQuestion() {
        if (!AppState.game.loaded) {
            loadQuestions();
            return;
        }

        if (AppState.game.questions.length === 0) {
            DOM.gameStatement.textContent = T('no_questions');
            return;
        }

        // Берем случайный вопрос (для разнообразия)
        const randomIndex = Math.floor(Math.random() * AppState.game.questions.length);
        AppState.game.currentQuestion = AppState.game.questions[randomIndex];
        
        // Удаляем вопрос из массива, чтобы не повторялся в одной сессии
        AppState.game.questions.splice(randomIndex, 1);

        DOM.gameStatement.textContent = AppState.game.currentQuestion.text;
        DOM.gameFeedback.hidden = true;
        DOM.btnNext.hidden = true;
        DOM.btnMyth.disabled = false;
        DOM.btnTruth.disabled = false;
        
        MascotController.react('neutral');
    }

    function answer(userSaysTruth) {
        if (!AppState.game.currentQuestion) return;

        const correct = userSaysTruth === AppState.game.currentQuestion.truth;
        
        DOM.btnMyth.disabled = true;
        DOM.btnTruth.disabled = true;

        if (correct) {
            AppState.game.score++;
            AppState.game.streak++;
            AppState.game.correctTotal++;
            burstConfettiOptimized();
            
            if (DOM.gameStreakEl) {
                DOM.gameStreakEl.textContent = T('streak_msg', { count: AppState.game.streak });
            }
        } else {
            AppState.game.streak = 0;
            bumpGameMisses();
            if (DOM.gameStreakEl) DOM.gameStreakEl.textContent = '';
        }

        DOM.gameScore.textContent = AppState.game.score;

        // Раунд
        AppState.game.roundTotal++;
        if (correct) AppState.game.roundScore++;
        
        if (AppState.game.roundTotal >= 5) {
            saveGameRound();
            AppState.game.roundTotal = 0;
            AppState.game.roundScore = 0;
        }

        // Вердикт
        const realVerdict = AppState.game.currentQuestion.truth ? T('game_true') : T('game_myth');
        const verdictType = AppState.game.currentQuestion.truth ? 'true' : 'myth';
        
        DOM.gameVerdict.textContent = correct ? T('game_right') : T('game_wrong');
        DOM.gameVerdict.className = 'game-verdict ' + (correct ? 'right' : 'wrong');
        DOM.gameExplain.textContent = realVerdict + '. ' + (AppState.game.currentQuestion.explain || '');
        
        MascotController.react(verdictType);

        DOM.gameFeedback.hidden = false;
        DOM.btnNext.hidden = false;
    }

    function saveGameRound() {
        fetch('/api/save-round', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                score: AppState.game.score,
                streak: AppState.game.streak,
                correct: AppState.game.correctTotal
            })
        }).catch(e => console.error('Save round failed', e));
    }

    // ========================================================
    // 7. ОПТИМИЗИРОВАННЫЕ КОНФЕТТИ
    // ========================================================
    function burstConfettiOptimized() {
        const rect = DOM.btnMyth ? DOM.btnMyth.parentElement.getBoundingClientRect() : null;
        const cx = rect ? rect.left + rect.width / 2 : window.innerWidth / 2;
        const cy = rect ? rect.top : window.innerHeight / 3;

        for (let i = 0; i < CONFIG.confettiCount; i++) {
            createConfettiParticle(cx, cy);
        }
    }

    function createConfettiParticle(cx, cy) {
        const p = document.createElement('div');
        p.className = 'confetti';
        p.textContent = ['🎉', '✨', '💜', '⭐'][Math.floor(Math.random() * 4)];
        p.style.cssText = `
            position: fixed;
            pointer-events: none;
            z-index: 9999;
            font-size: \${12 + Math.random() * 14}px;
            left: \${cx}px;
            top: \${cy}px;
            opacity: 1;
        `;
        document.body.appendChild(p);

        const angle = Math.random() * Math.PI * 2;
        const dist = 60 + Math.random() * 130;
        const duration = 900 + Math.random() * 600;
        
        const animation = p.animate([
            { transform: 'translate(0,0) rotate(0deg)', opacity: 1 },
            { transform: `translate(${Math.cos(angle) * dist}px, ${(Math.sin(angle) * dist - 40)}px) rotate(\${Math.random() * 360 - 180}deg)`, opacity: 0 }
        ], { duration, easing: 'cubic-bezier(0.2,0.8,0.3,1)' });

        animation.onfinish = () => p.remove();
    }

    // ========================================================
    // 8. БЛОГ И СТАТИСТИКА
    // ========================================================

    function fetchBlogPosts() {
        if (!DOM.blogPostsList) return;
        fetch('/api/posts')
            .then(r => r.json())
            .then(data => {
                AppState.blog.posts = data.posts || MOCK_POSTS;
                renderBlogPosts();
            })
            .catch(e => {
                console.warn('Using mock posts', e);
                AppState.blog.posts = MOCK_POSTS;
                renderBlogPosts();
            });
    }

    function escapeHtml(text) {
        if (!text) return '';
        return text
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#039;");
    }

    function renderBlogPosts() {
        if (!DOM.blogPostsList) return;
        
        const likedPosts = JSON.parse(localStorage.getItem('blog_likes') || '');
        AppState.blog.likedPosts = likedPosts;

        if (!AppState.blog.posts.length) {
            DOM.blogPostsList.innerHTML = `<p class="blog-empty">\${T('blog_empty')}</p>`;
            return;
        }

        DOM.blogPostsList.innerHTML = AppState.blog.posts.map(p => {
            const isLiked = likedPosts.includes(p.row_index);
            return `
            <article class="blog-post">
                <h4 class="blog-post-title">\${escapeHtml(p.title)}</h4>
                <div class="blog-post-meta">${p.date} · ${escapeHtml(p.author)}</div>
                <div class="blog-post-content">\${escapeHtml(p.content)}</div>
                <div class="blog-post-footer">
                    <button class="blog-like-btn \${isLiked ? 'liked' : ''}"
                            onclick="likeBlogPost(\${p.row_index}, this)"
                            \${isLiked ? 'disabled' : ''}>
                        💜 <span>\${p.likes}</span>
                    </button>
                </div>
            </article>
            `;
        }).join('');
    }

    window.likeBlogPost = async function(rowIndex, btn) {
        const likedPosts = AppState.blog.likedPosts;
        if (likedPosts.includes(rowIndex)) return;

        try {
            const res = await fetch('/api/post/like', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ row_index: rowIndex })
            });
            const data = await res.json();
            if (data.status === 'ok') {
                likedPosts.push(rowIndex);
                localStorage.setItem('blog_likes', JSON.stringify(likedPosts));
                btn.classList.add('liked');
                btn.disabled = true;
                btn.querySelector('span').textContent = data.likes;
            }
        } catch (e) { console.error(e); }
    };

    function initBlogAdmin() {
        if (!DOM.blogAdminForm) return;

        let username = localStorage.getItem('veraUser');
        if (!username) {
            const cookieMatch = document.cookie.match(/pp_user=([^;]+)/) || ;
            if (cookieMatch) username = decodeURIComponent(cookieMatch);
        }

        AppState.user.name = username;
        AppState.user.isAdmin = username && CONFIG.admins.includes(username.toLowerCase());
        DOM.blogAdminForm.hidden = !AppState.user.isAdmin;
    }

    function updatePlatformBar() {
        fetch('/api/stats')
            .then(r => r.json())
            .then(renderPlatformBar)
            .catch(() => renderPlatformBar(null));
    }

    function renderPlatformBar(data) {
        const setTextSafe = (id, val) => {
            const el = document.getElementById(id);
            if (el) el.textContent = val;
        };
        
        setTextSafe('pbRating', data?.rating ?? '—');
        setTextSafe('pbBestPlayer', data?.best_player ?? '—');

        const mythText = data?.myth_of_day || '—';
        setTextSafe('pbMythOfDay', mythText.length > 38 ? mythText.slice(0, 38) + '…' : mythText);

        let misses = 0;
        try {
            const m = JSON.parse(localStorage.getItem('veraMisses') || '{}');
            if (m.day === new Date().toDateString()) misses = m.count || 0;
        } catch (e) {}
        setTextSafe('pbGameMisses', String(misses));
    }

    function bumpGameMisses() {
        try {
            const today = new Date().toDateString();
            let data = JSON.parse(localStorage.getItem('veraMisses') || '{}');
            if (data.day !== today) data = { day: today, count: 0 };
            data.count++;
            localStorage.setItem('veraMisses', JSON.stringify(data));

            const el = document.getElementById('pbGameMisses');
            if (el && !document.getElementById('platformBar').hidden) {
                el.textContent = String(data.count);
            }
        } catch (e) { console.error(e); }
    }

    // ========================================================
    // 9. ТЕМА И ИНИЦИАЛИЗАЦИЯ
    // ========================================================

    function applyTheme() {
        const saved = localStorage.getItem('veraTheme');
        const systemPref = window.matchMedia('(prefers-color-scheme: dark)').matches;
        let theme = saved || (systemPref ? 'dark' : 'light');
        document.body.classList.toggle('dark', theme === 'dark');
        
        if (DOM.themeBtn) {
            DOM.themeBtn.textContent = theme === 'dark' ? '☀️ Светлая' : '🌙 Темная';
        }
    }

    // ========================================================
    // 10. ЗАПУСК
    // ========================================================

    document.addEventListener('DOMContentLoaded', () => {
        initDOM();
        
        // Тема
        applyTheme();
        if (DOM.themeBtn) {
            DOM.themeBtn.addEventListener('click', () => {
                const current = localStorage.getItem('veraTheme') || 'light';
                const next = current === 'dark' ? 'light' : 'dark';
                localStorage.setItem('veraTheme', next);
                applyTheme();
            });
        }

        // Язык
        const savedLang = localStorage.getItem('veraLang') || 'ru';
        setLanguage(savedLang);

        // Игра
        if (DOM.btnMyth) DOM.btnMyth.addEventListener('click', () => answer(false));
        if (DOM.btnTruth) DOM.btnTruth.addEventListener('click', () => answer(true));
        if (DOM.btnNext) DOM.btnNext.addEventListener('click', nextQuestion);
        
        // Если панель игры видна, стартуем сразу
        if (DOM.gamePanel && !DOM.gamePanel.hidden) {
            nextQuestion();
        }

        // Блог
        initBlogAdmin();
        fetchBlogPosts();
        
        if (DOM.blogCreateBtn) {
            DOM.blogCreateBtn.addEventListener('click', async () => {
                const title = DOM.blogPostTitle?.value.trim();
                const content = DOM.blogPostContent?.value.trim();
                const status = DOM.blogPostStatus;
                
                if (!title || !content) {
                    status.textContent = 'Заполните заголовок и текст';
                    return;
                }
                
                const username = AppState.user.name;
                if (!username) {
                    status.textContent = 'Авторизуйтесь для создания поста';
                    return;
                }

                try {
                    const res = await fetch('/api/post', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ title, content, username })
                    });
                    const data = await res.json();
                    if (data.status === 'ok') {
                        if(DOM.blogPostTitle) DOM.blogPostTitle.value = '';
                        if(DOM.blogPostContent) DOM.blogPostContent.value = '';
                        status.textContent = '✅ ' + data.message;
                        fetchBlogPosts();
                    } else {
                        status.textContent = data.error || 'Ошибка сервера';
                    }
                } catch (e) {
                    console.error(e);
                    status.textContent = 'Ошибка отправки';
                }
            });
        }

        // Статистика платформы
        updatePlatformBar();

        // Глобальный обработчик ошибок
        window.onerror = (msg, url, line, col, error) => {
            console.error(`Error: ${msg} at ${url}:${line}:${col}`, error);
            // Здесь можно отправить ошибку на бэкенд для мониторинга
        };
    });

})();
