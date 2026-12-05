# Quiz Bot

Two ways to run the same quiz (`questions.yaml`): a **website** for live events and a **Telegram bot**.

## Сайт для квиза (Docker)

- **`/`** — страница участника: вводит имя, отвечает с телефона, видит таймер, «Верно / Неверно» и своё место.
- **`/screen`** — большой экран (проектор / ТВ): QR-код для входа, вопрос, таймер, «ответили N из M», после закрытия — правильный ответ и сколько выбрали каждый вариант; лидерборд. Клавиша `F` — полный экран.
- **`/admin`** — пульт ведущего (по паролю): следующий вопрос, закрыть, пауза таймера (или пробел), +15 с, переключение экрана «вопрос ↔ лидерборд», таймер, удаление участников, экспорт CSV, сброс.

### Запуск в Docker — по шагам

Нужен только Docker с плагином Compose (Linux, macOS или Windows). Python ставить не надо, всё внутри контейнера.

**1. Docker запущен?**

```bash
docker info > /dev/null && echo "Docker работает"
```

Если ответ — `Cannot connect to the Docker daemon`, служба Docker не запущена. На Linux:
`sudo systemctl enable --now docker` (или `sudo service docker start`, если нет systemd).
На macOS и Windows запустите Docker Desktop.

**2. Настройки** (один раз)

```bash
cp .env.example .env
```

В `.env` поменяйте:

| Переменная | Что это |
|---|---|
| `ADMIN_PASSWORD` | пароль пульта ведущего — обязательно своё значение |
| `QUIZ_FILE` | какой квиз играть, путь от корня проекта, например `new_year_quiz/questions.yaml` |
| `QUIZ_TITLE` | заголовок на экране ожидания |
| `DEFAULT_TIME` | секунд на вопрос, если у вопроса нет своего `time:` (0 — без таймера) |
| `WEB_PORT` | порт на этом компьютере (по умолчанию 8000) |
| `RESUME_ON_START` | `0` — каждый старт начинает квиз заново; `1` — продолжить прошлую игру после сбоя |

`.env` не попадает в git.

**3. Старт**

```bash
# с публичной ссылкой через интернет (бесплатный Cloudflare Tunnel) — участники заходят со своего мобильного интернета
docker compose --profile tunnel up -d --build

# или только локальная сеть: участники в той же Wi-Fi сети заходят на http://<IP этого компьютера>:8000
docker compose up -d --build
```

Первая сборка занимает пару минут, дальше — секунды.

**4. Открыть страницы**

- Пульт ведущего: `http://localhost:8000/admin`, пароль — `ADMIN_PASSWORD`.
- Большой экран: `http://localhost:8000/screen`, нажмите `F` для полного экрана и один раз кликните по странице, чтобы видео в вопросах играло со звуком.
- Участники сканируют QR-код с большого экрана.

Если компьютер с Docker — удалённый сервер, `localhost` откроется только на нём самом. С другого компьютера
откройте те же страницы по публичной ссылке туннеля: `https://….trycloudflare.com/admin` и `/screen`.

Публичная ссылка сама появляется на экране и в пульте через несколько секунд после старта. Узнать её из терминала:

```bash
docker compose logs tunnel | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' | tail -1
```

Ссылка меняется при каждом перезапуске туннеля, поэтому перезапускайте до того, как показали QR-код залу.
Постоянный адрес (свой домен) можно указать в `PUBLIC_URL`.

**5. Каждый старт — новый квиз**

После `up` (и после перезапуска контейнера) квиз не начат: участники после ввода имени видят только экран ожидания,
вопросы скрыты, пока ведущий не нажмёт «▶ Вопрос 1». Участники прошлой игры вводят имя заново.
Если сервер упал посреди игры и надо продолжить с того же места — поставьте `RESUME_ON_START=1` и перезапустите.

**Полезные команды**

```bash
docker compose --profile tunnel ps            # что запущено
docker compose --profile tunnel logs -f web   # журнал сервера
docker compose --profile tunnel up -d --build # после обновления кода (git pull)
docker compose --profile tunnel restart web   # перезапуск = новый квиз
docker compose --profile tunnel down          # остановить всё
docker compose down -v                        # остановить и удалить сохранённые ответы
```

Изменили вопросы или картинки — пересборка не нужна: нажмите в пульте «Перечитать вопросы».
Результаты игры — кнопка «Экспорт CSV» в пульте (до перезапуска).

### Вопросы

Какой файл играть, задаётся в `.env`: `QUIZ_FILE=new_year_quiz/questions.yaml` (путь от корня проекта),
`QUIZ_TITLE` — заголовок на экране ожидания. Картинки лежат в папке `media/` рядом с файлом вопросов.

Формат тот же, что у бота, плюс необязательные поля (полный пример — `new_year_quiz/questions.yaml`; папка с квизом в git не входит, чтобы ответы не утекли до игры):

```yaml
q1:
  section: ИИ в 2026          # блок, показывается рядом с номером вопроса
  text: "Что на картинке?"
  time: 20                    # секунд на вопрос (иначе таймер по умолчанию, 0 = без таймера)
  image: sun.jpg              # картинка к вопросу
  video: clip.mp4             # видео: только на большом экране, стартует вместе с вопросом
  details: |-                 # мелкий многострочный текст под вопросом
    1. ...
  code: |-                    # блок кода
    print("hi")
  link: https://...           # кнопка-ссылка на телефонах (например, видео)
  link_text: Видео
  options:
    - [Солнце, A]
    - ["1,6 трлн", B]         # текст с запятой — в кавычках
  correct: A
  answer_title: Почему Солнце # слайд ответа после закрытия вопроса
  answer_text: Пояснение...
  answer_image: sun_answer.png
```

Видео играет только на большом экране (телефоны его не грузят). Чтобы оно стартовало со звуком,
один раз кликните по странице `/screen` перед игрой (например, кнопкой полного экрана) — иначе браузер
включит его без звука. Управлять видео можно из пульта: «▶ Играть», «⏸ Пауза», «⟲ Сначала».

После правки файла нажмите в пульте «Перечитать вопросы» — перезапуск не нужен.

### Как идёт игра

1. Участники сканируют QR на экране и вводят имя. Если телефон заснул или пропала связь, страница сама переподключится; имя и ответы сохраняются.
2. «▶ Вопрос N» — вопрос появляется у всех, идёт таймер. Когда время выходит, вопрос закрывается сам (или раньше — кнопкой «Закрыть и показать ответ»).
3. «⏸ Пауза таймера» (или пробел в пульте) замораживает отсчёт у всех — отвечать при этом можно; «▶ Продолжить таймер» запускает его с того же места. Пауза переживает перезапуск сервера.
4. «Лидерборд» показывает таблицу на экране, «Экран: вопрос» возвращает обратно. Следующий вопрос сам возвращает экран к вопросам.
5. «Завершить квиз» — итоги на экране и место каждого у него на телефоне.

Очки: 1 за верный ответ; при равенстве выше тот, у кого меньше суммарное время верных ответов.

### Нагрузка и тесты

Сервер — один процесс FastAPI с WebSocket; состояние в памяти, копия в SQLite.
Нагрузочный прогон: 500 участников — 0 ошибок, вопрос доходит до всех примерно за 50 мс.

```bash
cd web
pip install -r requirements-dev.txt
pytest                                                         # тесты
python loadtest.py --url http://localhost:8000 --password <ADMIN_PASSWORD> --players 150 --rounds 2
```

`loadtest.py` сбрасывает квиз — не запускайте его во время настоящей игры.

## Telegram bot

Telegram bot for running multiple-choice quizzes: one admin sends questions to all participants; answers are collected via inline buttons and scored automatically.

### Setup

1. **Environment**
   ```bash
   cp .env.example .env
   # Edit .env: set BOT_TOKEN (from @BotFather) and ADMIN_IDS (comma-separated; your Telegram user ID).
   ```

2. **Questions**
   ```bash
   cp questions.yaml.example questions.yaml
   # Edit questions.yaml with your questions (see example format).
   ```

3. **Run**
   ```bash
   pip install -r requirements.txt
   python bot.py
   ```

### Main functionality

- **Participants:** Send `/start` to register. They receive questions as the admin sends them and answer with inline buttons (one answer per question).
- **Admin:** Same `/start` identifies you as admin; you do not appear in the participant list.
- **Quiz flow:** Admin runs `/start_quiz`, then sends questions with `/q1`, `/q2`, … (one command per question ID in `questions.yaml`). Use `/close` to close the current question and broadcast the correct answer to everyone. `/stop_quiz` stops accepting new answers.
- **Leaderboard:** `/leaderboard` shows top 10 by score (admin only); it can be broadcast to all participants.
- **Export:** `/export` (admin) downloads a CSV of all answers and totals.
- **Reset:** `/reset` (admin, with confirmation) clears participants and answers for a new run.

### Tests

```bash
pytest test_bot.py -v
```

(Use the project `venv` if you have one: `venv/bin/pytest test_bot.py -v`.)
