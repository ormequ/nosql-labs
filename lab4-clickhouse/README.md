# Лабораторная работа 4. Эксплуатация ClickHouse: сбор и визуализация сервисных метрик

Система сбора, хранения и визуализации сервисных метрик на ClickHouse и Grafana, развернутая Ansible на одной VM

## 1. Уровень аналитики

Уровень аналитики: **сервисные метрики и логи** (второй уровень пирамиды из задания). Покрывает оба слоя этого уровня: "Приложение" (HTTP-запросы сервисов) и "Среда исполнения" (память и сборка мусора их экземпляров)

## 2. Задача и вопросы системы

Данные описывают пять вымышленных микросервисов (billing-api, auth-service, orders-api, search-api, notify-worker), которые принимают HTTP-запросы. Каждый сервис работает в трех экземплярах, например `orders-api-1`, `orders-api-2`, `orders-api-3`. Система отвечает на вопросы дежурного инженера:

1. Какой трафик (RPS) идет через каждый сервис прямо сейчас?
2. Не растет ли доля ошибок 5xx?
3. Каковы задержки p50/p95/p99 и какие эндпоинты самые медленные?
4. Не течет ли память у какого-то экземпляра и не растут ли вместе с ней паузы сборщика мусора?

## 3. Показатели и их обоснование

| Вопрос | Показатель | Зачем нужен |
|---|---|---|
| 1. Трафик | RPS по сервисам | падение до нуля значит, что сервис лежит. Сравнение между сервисами показывает перераспределение трафика |
| 2. Ошибки | доля 5xx, % | прямой сигнал для алерта: рост доли серверных ошибок - первое, что проверяет дежурный |
| 3. Задержки | перцентили задержки p50/p95/p99 | перцентили, а не среднее: среднее прячет медленный хвост |
| 3. Задержки | топ эндпоинтов по медианной задержке | указывает, какой код оптимизировать первым |
| 4. Память | RSS по экземплярам, MiB | слой среды исполнения: утечка видна как рост памяти одного экземпляра, который сбрасывается только перезапуском |
| 4. Память | GC-паузы по экземплярам, ms | чем больше куча, тем дольше сборка мусора, поэтому паузы растут вместе с утечкой |

## 4-5. Развертывание и схема ClickHouse

Ansible я запускаю со своего Mac из папки `lab4-clickhouse/ansible`. Адрес VM inventory берет из переменной окружения `LAB4_CH_HOST`, так что в репозитории адресов нет. Пароли лежат в `group_vars/lab4/vault.yml`. Этот файл в `.gitignore`, а в репозитории есть образец `vault.example.yml`. Путь к паролю от vault задает `ANSIBLE_VAULT_PASSWORD_FILE`. Все времена в отчете указаны в UTC

```bash
export LAB4_CH_HOST=<адрес VM>
export ANSIBLE_VAULT_PASSWORD_FILE=<путь к файлу с паролем vault>
cd lab4-clickhouse/ansible
```

Модули ClickHouse для Ansible лежат в коллекции community.clickhouse, ее версия закреплена в `requirements.yml`:

```bash
ansible-galaxy collection install -r requirements.yml
```

```text
Starting galaxy collection install process
Nothing to do. All requested collections are already installed. If you want to reinstall them, consider using `--force`.
```

Первый прогон на чистой VM:

```bash
ansible-playbook site.yml
```

```text
...
PLAY RECAP *********************************************************************
ch-vm                      : ok=34   changed=28   unreachable=0    failed=0    skipped=0    rescued=0    ignored=0   
```

Второй прогон ничего не меняет, changed=0:

```bash
ansible-playbook site.yml
```

```text
...
PLAY RECAP *********************************************************************
ch-vm                      : ok=29   changed=0    unreachable=0    failed=0    skipped=2    rescued=0    ignored=0   
```

Линтер из той же папки проходит с профилем `production`:

```bash
ansible-lint
```

```text
...
Passed: 0 failure(s), 0 warning(s) in 29 files processed of 33 encountered. Last profile that met the validation criteria was 'production'.
```

Модулям community.clickhouse нужен Python-пакет clickhouse-driver. Сначала я поставил его из apt, `python3-clickhouse-driver`, но в Ubuntu 22.04 там версия 0.2.3, и первый же модуль упал с `'Client' object has no attribute 'disconnect_connection'`. Поэтому роль `clickhouse` создает один venv `/opt/clickhouse-venv` с clickhouse-driver 0.2.11, и из него работают и модули, и генератор

ClickHouse ставится из официального apt-репозитория packages.clickhouse.com и обслуживается systemd. Версия зафиксирована в `roles/clickhouse/defaults/main.yml`, без `state: latest`, а три пакета ClickHouse стоят на hold, чтобы `apt upgrade` не подтянул 26.x. Дальше команды идут на VM:

```bash
clickhouse-server --version
```

```text
ClickHouse server version 25.10.3.100 (official build).
```

Процессор VM - Xeon E5-2630 v2, AVX2 в нем нет. Почему из-за этого стоит 25.10, а не свежая 26.x, рассказано в разделе "Что было сложно, а что интересно":

```bash
lscpu | grep 'Model name'
```

```text
Model name:                              Intel(R) Xeon(R) CPU E5-2630 v2 @ 2.60GHz
```

```bash
grep -c avx2 /proc/cpuinfo
```

```text
0
```

Все три сервиса включены в автозагрузку и запущены. Строки вывода идут в том же порядке, что и юниты в команде:

```bash
systemctl is-enabled clickhouse-server generator grafana-server
```

```text
enabled
enabled
enabled
```

```bash
systemctl is-active clickhouse-server generator grafana-server
```

```text
active
active
active
```

Автозагрузку я проверил еще и перезагрузкой VM, после нее все три сервиса поднялись сами:

```bash
reboot
```

```bash
uptime -p
```

```text
up 0 minutes
```

```bash
systemctl is-active clickhouse-server generator grafana-server
```

```text
active
active
active
```

У встроенного пользователя `default` после установки пакета пароля нет, и у него есть все права. Тогда любой процесс на VM, в том числе сам генератор под своей системной учеткой, мог бы зайти в ClickHouse как `default` и обойти все ограничения ниже. Роль кладет в `users.d/default-password.xml` хеш пароля из vault, а модули community.clickhouse входят с этим паролем через `module_defaults` в `site.yml`. Без пароля сервер теперь отказывает:

```bash
clickhouse-client --query "SELECT 1"
```

```text
Code: 516. DB::Exception: Received from localhost:9000. DB::Exception: default: Authentication failed: password is incorrect, or there is no user with such name.
...
```

Пароль клиент берет из переменной окружения `CLICKHOUSE_PASSWORD`, так он не попадает в аргументы команды. Значение - из vault:

```bash
export CLICKHOUSE_PASSWORD=<пароль>
```

Таблица событий - `service_metrics.http_events`. Движок - обычный `MergeTree`: события только дописываются, дедупликация и предварительная агрегация не нужны, так что ReplacingMergeTree, SummingMergeTree и AggregatingMergeTree тут ничего не дают. Сервер один, поэтому ReplicatedMergeTree тоже не нужен. Так схему видит сам сервер:

```bash
clickhouse-client --query "SHOW CREATE TABLE service_metrics.http_events" --format TSVRaw
```

```text
CREATE TABLE service_metrics.http_events
(
    `ts` DateTime64(3, 'UTC'),
    `service` LowCardinality(String),
    `endpoint` LowCardinality(String),
    `status` UInt16,
    `duration_ms` UInt32,
    `trace_id` UUID,
    `instance` LowCardinality(String)
)
ENGINE = MergeTree
PARTITION BY toDate(ts)
ORDER BY (service, endpoint, ts)
TTL toDate(ts) + toIntervalDay(14)
SETTINGS index_granularity = 8192
```

Движок, ключ партиционирования и ключ сортировки обеих таблиц базы (вторая, `runtime_metrics`, описана ниже) - отдельным запросом к `system.tables`:

```bash
clickhouse-client --query "SELECT engine, partition_key, sorting_key FROM system.tables WHERE database = 'service_metrics'"
```

```text
MergeTree	toDate(ts)	service, endpoint, ts
MergeTree	toDate(ts)	service, instance, ts
```

Обоснование каждой колонки:

- `ts DateTime64(3, 'UTC')` - миллисекундная точность времени события. UTC, чтобы не зависеть от часового пояса VM
- `service`, `endpoint`, `instance` - `LowCardinality(String)`: словарное кодирование, у таких полей от единиц до десятков значений. Строка хранится один раз, а в колонке лежат короткие номера. Метод HTTP входит в имя эндпоинта (`GET /api/v1/search`), поэтому отдельной колонки под него нет
- `status UInt16` - целое без знака, диапазона 0-65535 хватает для любого HTTP-кода
- `duration_ms UInt32` - задержка в миллисекундах: без знака и с запасом до ~4.29 млрд, чтобы медленный хвост и аномальные пики не обрезались
- `trace_id UUID` - идентификатор трейса, по нему медленный запрос находится в системе трассировки. Почему `UUID`, а не строка, рассказано в разделе "Батчи, сжатие и ключ сортировки на практике"

Обоснование ключа сортировки - `ORDER BY (service, endpoint, ts)`:

- каждый запрос дашборда фильтрует по `service`, затем по интервалу времени, поэтому `service` стоит первым: первичный ключ применяется слева направо по столбцам, и фильтр по первому столбцу отсекает лишние гранулы без чтения данных
- `endpoint` вторым сужает выборку для панели топа эндпоинтов, где группировка идет после фильтра по `service`
- у такого порядка есть цена. `ts` стоит третьим, поэтому для фильтра по `service` и времени индекс не находит нужный диапазон сразу, а проверяет гранулы по очереди. В плане EXPLAIN это `generic exclusion search`, сам план в разделе "Батчи, сжатие и ключ сортировки на практике". Отсекает индекс при этом меньше, чем если бы `ts` стоял вторым. Я оставил так: суточные партиции и MinMax-индекс по `ts` и так отсекают лишнее до чтения данных, а `endpoint` на втором месте нужен панели топа эндпоинтов

Обоснование партиционирования `PARTITION BY toDate(ts)`:

- TTL считается от `toDate(ts)`, то есть от того же выражения, что и ключ партиции. У всех строк куска одна дата, поэтому они устаревают одновременно, и сервер удаляет кусок целиком, а не переписывает его построчно
- фильтр времени в запросах дашборда ложится на суточные партиции: полные дни вне окна просто не читаются

TTL - 14 суток (`TTL toDate(ts) + toIntervalDay(14)`): событийные логи старше двух недель не нужны, а объем на диске ограничен

Вторая таблица - `service_metrics.runtime_metrics`, метрики среды исполнения. В ней раз в 10 секунд появляется по одной строке на каждый из 15 экземпляров:

```bash
clickhouse-client --query "SHOW CREATE TABLE service_metrics.runtime_metrics" --format TSVRaw
```

```text
CREATE TABLE service_metrics.runtime_metrics
(
    `ts` DateTime('UTC'),
    `service` LowCardinality(String),
    `instance` LowCardinality(String),
    `rss_mb` UInt16,
    `gc_pause_ms` Float32
)
ENGINE = MergeTree
PARTITION BY toDate(ts)
ORDER BY (service, instance, ts)
TTL toDate(ts) + toIntervalDay(14)
SETTINGS index_granularity = 8192
```

RSS и GC-пауза описывают экземпляр в момент времени, а не отдельный запрос. Если хранить их колонками в `http_events`, одно и то же значение повторялось бы в каждой строке запроса, а их днем около 150 в секунду. В отдельной таблице 15 экземпляров дают полторы строки в секунду. Обоснование колонок и ключей:

- `ts DateTime('UTC')` - секундной точности хватает, замер делается раз в 10 секунд
- `service`, `instance` - `LowCardinality(String)`: 5 сервисов и 15 экземпляров, имена экземпляров те же, что в `http_events`, так что обе таблицы можно сопоставить по `instance`
- `rss_mb UInt16` - память процесса в мегабайтах целым числом, до 65535 МиБ хватает с запасом
- `gc_pause_ms Float32` - паузы бывают короче миллисекунды, а панель считает по ним среднее, поэтому дробное число
- `ORDER BY (service, instance, ts)` - обе панели фильтруют по `service` и рисуют отдельную линию на каждый экземпляр
- партиции по дням и TTL 14 суток такие же, как у `http_events`, по тем же причинам

## 6. Сбор данных

Источник - разработанный мной генератор событий (`ansible/roles/generator/files/generator.py`). Он:

- задает темп одной функцией `rps_for` с суточной сезонностью и для заливки истории (`backfill`), и для живого потока, поэтому на стыке истории и потока нет скачка. У каждого эндпоинта своя медианная задержка, от 3 мс у `GET /health` до 900 мс у `GET /api/v1/search`. Ошибок 5xx около 1%, это ниже порога 3% на панели
- перед стартом заливает историю за двое суток (`backfill 2`), чтобы панели за двое суток были заполнены сразу. Заливка одноразовая: перед ней роль проверяет `SELECT count() ... WHERE ts < today()`, и запускает заливку, только если истории еще нет
- работает как systemd-сервис `generator.service` на той же VM и вставляет события через native-протокол одним INSERT раз в 10 секунд, уже после того как эти 10 секунд прошли. Так ни одна строка не получает метку времени из будущего
- в том же цикле вторым INSERT пишет в `runtime_metrics` по строке на каждый экземпляр, и в живом потоке, и в заливке истории. RSS обычного экземпляра случайно блуждает в пределах 200 ± 40 МиБ. У `orders-api-2` я заложил утечку: его память растет примерно на 300 МиБ в сутки и сбрасывается при ежедневном перезапуске в 03:00 UTC. GC-пауза растет вместе с памятью, когда та выше 240 МиБ

Живой темп я смотрю по закрытым минутам, когда с конца первого прогона прошло больше 10 минут: заливка истории к этому времени давно закончилась, и в таблицу пишет только поток. Около 9 300 строк в минуту:

```bash
clickhouse-client --query "SELECT toStartOfMinute(ts) AS minute, count() AS rows FROM service_metrics.http_events WHERE ts >= toStartOfMinute(now()) - INTERVAL 5 MINUTE AND ts < toStartOfMinute(now()) GROUP BY minute ORDER BY minute"
```

```text
2026-11-28 12:54:00	9289
2026-11-28 12:55:00	9312
2026-11-28 12:56:00	9315
2026-11-28 12:57:00	9295
2026-11-28 12:58:00	9305
```

Каждые 10 секунд генератор делает два INSERT, и в журнале запросов видно, сколько строк пришло за раз: 1551 событие в `http_events` (около 13:00 UTC модель дает примерно 155 событий в секунду) и 15 строк, по одной на экземпляр, в `runtime_metrics`:

```bash
clickhouse-client --query "SELECT event_time, written_rows FROM system.query_log WHERE user = 'ch_generator' AND type = 'QueryFinish' ORDER BY event_time DESC LIMIT 6"
```

```text
2026-11-28 12:59:37	1551
2026-11-28 12:59:37	15
2026-11-28 12:59:27	1551
2026-11-28 12:59:27	15
2026-11-28 12:59:17	1551
2026-11-28 12:59:17	15
```

Строк с меткой времени из будущего в таблице нет:

```bash
clickhouse-client --query "SELECT count() FROM service_metrics.http_events WHERE ts > now64(3)"
```

```text
0
```

Размер батча диктует сама база. Первая версия генератора вставляла по 70-160 строк за вставку, и суточная партиция набрала 1649 кусков: MergeTree не успевал их сливать. Это известная ошибка с мелкими вставками, при таком темпе сервер со временем начинает отказывать во вставке с "too many parts". После перехода на одну вставку раз в 10 секунд в полном дне истории `http_events` 8 кусков, а в текущем дне 6 (таблица ниже в разделе "Батчи, сжатие и ключ сортировки на практике"). async_insert я не стал использовать: буферизация на сервере ничего не дает клиенту, который и так вставляет пачками

Сначала заливка истории делала INSERT на каждую модельную минуту и за сорок минут дошла только до половины. С шагом в 10 минут обращений к серверу в десять раз меньше, и первый прогон плейбука вместе с заливкой двух суток истории занимает 28 минут

Еще одна ошибка была в догоняющей заливке: остаток окна до `now()` сжимался до миллисекунд, `int(rps * span)` давал ноль событий, и цикл 35 минут вставлял пустые батчи, не выходя. Теперь он выходит, когда до `now()` остается меньше секунды

Самая неприятная проблема - я долго ее не замечал. Заливка истории была оформлена командой с `changed_when: false`: задача считалась "никогда не меняющей состояние", хотя каждый прогон плейбука заново запускал заливку истории, тогда за трое суток. Я проверял идемпотентность повторным прогоном и смотрел на `changed=0` в PLAY RECAP - все выглядело в порядке. А по факту второй прогон вставил ту же историю еще раз: в днях истории строк стало ровно вдвое больше. `changed=0` был ложным: его давала не сама задача, а `changed_when: false`, которая скрывала изменения. Теперь перед заливкой роль читает `SELECT count() ... WHERE ts < today()` модулем `clickhouse_client` и запускает `backfill` только при пустой истории, а сама задача помечена `changed_when: true` - повторный прогон пропускает ее по `when`

В ClickHouse два выделенных пользователя (пароли - Ansible Vault, создаются модулями `clickhouse_user` и `clickhouse_grants` из коллекции community.clickhouse):

- `ch_generator` - только `INSERT` в две таблицы, `http_events` и `runtime_metrics`, сеть 127.0.0.1
- `ch_grafana` - `SELECT ON service_metrics.*`, сеть 127.0.0.1

```bash
clickhouse-client --query "SHOW GRANTS FOR ch_generator"
```

```text
GRANT INSERT ON service_metrics.http_events TO ch_generator
GRANT INSERT ON service_metrics.runtime_metrics TO ch_generator
```

```bash
clickhouse-client --query "SHOW GRANTS FOR ch_grafana"
```

```text
GRANT SELECT ON service_metrics.* TO ch_grafana
```

Ограничение по сети видно в описании пользователей. Адрес 127.0.0.1 ClickHouse показывает как `HOST LOCAL`, то есть пускает только локальные подключения:

```bash
clickhouse-client --query "SHOW CREATE USER ch_generator"
```

```text
CREATE USER ch_generator IDENTIFIED WITH sha256_password HOST LOCAL
```

```bash
clickhouse-client --query "SHOW CREATE USER ch_grafana"
```

```text
CREATE USER ch_grafana IDENTIFIED WITH sha256_password HOST LOCAL
```

Проверка ограничений на живой системе - генератор не может читать таблицу событий, Grafana не может вставлять. Каждый пользователь входит со своим паролем из vault:

```bash
export CLICKHOUSE_PASSWORD=<пароль генератора>
```

```bash
clickhouse-client --user ch_generator --query "SELECT count() FROM service_metrics.http_events"
```

```text
Received exception from server (version 25.10.3):
Code: 497. DB::Exception: Received from localhost:9000. DB::Exception: ch_generator: Not enough privileges. To execute this query, it's necessary to have the grant SELECT for at least one column on service_metrics.http_events. (ACCESS_DENIED)
(query: SELECT count() FROM service_metrics.http_events)
```

```bash
export CLICKHOUSE_PASSWORD=<пароль Grafana>
```

```bash
clickhouse-client --user ch_grafana --query "INSERT INTO service_metrics.http_events VALUES (now64(3), 1, 1, 1, 1, 1, 1)"
```

```text
Received exception from server (version 25.10.3):
Code: 497. DB::Exception: Received from localhost:9000. DB::Exception: ch_grafana: Not enough privileges. To execute this query, it's necessary to have the grant INSERT(ts, service, endpoint, status, duration_ms, trace_id, instance) ON service_metrics.http_events. (ACCESS_DENIED)
(query: INSERT INTO service_metrics.http_events VALUES (now64(3), 1, 1, 1, 1, 1, 1))
```

Дальше снова пароль `default`:

```bash
export CLICKHOUSE_PASSWORD=<пароль>
```

## 7-8. Grafana и дашборд

Grafana ставится deb-пакетом из релизов на GitHub, версия закреплена в `roles/grafana/defaults/main.yml`. Плагин grafana-clickhouse-datasource ставится через `grafana cli`, его версия тоже закреплена. Источник данных и дашборд Grafana берет из файлов provisioning: `datasources/datasource.yml`, `dashboards/dashboard-provider.yml` и JSON-файла дашборда. Вручную в интерфейсе я ничего не настраиваю. Пароль администратора, пароль `ch_grafana` и адрес, на котором слушает Grafana, лежат в `/etc/grafana/lab4.env` с правами 0600, юнит читает его через `EnvironmentFile=`. Grafana слушает только loopback, веб-интерфейс доступен через SSH-туннель:

```bash
ss -ltnp | grep ':3000 '
```

```text
LISTEN 0      4096       127.0.0.1:3000      0.0.0.0:*    users:(("grafana",pid=878,fd=79))         
```

Здесь же всплыли две ошибки, из-за которых плейбук падал по очереди:

- пакет Grafana не создает ни каталог `/etc/systemd/system/grafana-server.service.d/` под drop-in, ни `/var/lib/grafana/dashboards`, и копирование файлов туда падало. Теперь оба каталога создаются задачами `file: state=directory` перед копированием
- grafana-server ушел в бесконечный перезапуск (`NRestarts=70`). Файлы provisioning я копировал с владельцем root, а сервер работает от пользователя `grafana` и не смог прочитать `/etc/grafana/provisioning/dashboards/dashboard-provider.yml`. Помогло `owner: grafana` в задаче копирования

Переменная `$service` - шаблонная, значения берутся прямо из ClickHouse (`SELECT DISTINCT service ...`), выбор нескольких сервисов идет через `service IN (${service:singlequote})`

![Дашборд Grafana, все сервисы за двое суток](screenshots/01-dashboard.png)

На скриншоте дашборд "HTTP events - service metrics" за последние двое суток, шесть панелей:

- на RPS видна суточная сезонность: днем пик, ночью ровное плато. История и живой поток считают темп одной моделью, поэтому на стыке у правого края скачка нет. Короткий провал в самом конце - минута перезагрузки VM, генератор тогда не работал
- доля 5xx держится около 1%, ниже желтой линии порога 3% (красная линия - 8%)
- в топе у каждого маршрута своя медиана, от 900 мс у поиска до 30 мс у десятого, `GET /api/v1/invoice`
- на панели RSS четырнадцать экземпляров идут плотной полосой 160-240 МиБ, а красная линия `orders-api-2` поднимается выше 500 МиБ и дважды падает обратно, в 03:00 UTC 27 и 28 ноября: это модельный перезапуск
- GC-паузы `orders-api-2` повторяют ту же пилу, от 2-4 до 17 мс, у остальных экземпляров они держатся в пределах 1-4 мс

Числа панели "Топ медленных эндпоинтов (медиана, ms)" за те же двое суток беру из ClickHouse тем же `quantileTDigest`, что и панель:

```bash
clickhouse-client --query "SELECT endpoint, round(quantileTDigest(0.5)(duration_ms)) AS median_ms, round(quantileTDigest(0.99)(duration_ms)) AS p99_ms FROM service_metrics.http_events WHERE ts >= now() - INTERVAL 2 DAY GROUP BY endpoint ORDER BY median_ms DESC LIMIT 4"
```

```text
GET /api/v1/search	900	2879
POST /api/v1/payment	180	576
POST /api/v1/order	120	384
POST /api/v1/login	89	288
```

Медленный эндпоинт лидирует по медиане: 900 мс против 180 у следующего, `POST /api/v1/payment`. Его p99 тоже далеко впереди - 2879 мс против 576. Числа совпадают с панелью, потому что и она, и запрос считают `quantileTDigest`

Утекающий экземпляр находится и без графика: достаточно сравнить размах RSS за последние сутки. У обычного экземпляра память гуляет в пределах 80 МиБ, а у `orders-api-2` размах больше 300 МиБ:

```bash
clickhouse-client --query "SELECT instance, min(rss_mb) AS min_mb, max(rss_mb) AS max_mb, max(rss_mb) - min(rss_mb) AS growth_mb FROM service_metrics.runtime_metrics WHERE ts >= now() - INTERVAL 1 DAY GROUP BY instance ORDER BY growth_mb DESC LIMIT 3"
```

```text
orders-api-2	170	529	359
billing-api-3	160	240	80
auth-service-2	160	240	80
```

![Дашборд с фильтром search-api](screenshots/02-dashboard-search.png)

Тот же дашборд с переменной `$service = search-api`: панели показывают оба маршрута сервиса вместе. Половина запросов сервиса идет в медленный поиск, поэтому на панели задержки p50 - сотни миллисекунд, p95 около 2000 мс, p99 около 2500 мс. В нижнем ряду три экземпляра `search-api`: их RSS блуждает в пределах 160-240 МиБ, GC-паузы держатся в пределах 1-4 мс, утечки у них нет. Провал RPS у правого края - минута перезагрузки VM

## 9. Архитектурная схема

```mermaid
flowchart LR
    subgraph VM["Одна VM (Ubuntu 22.04)"]
        G["Генератор событий (systemd)"]
        CH["ClickHouse 25.10 (native :9000)"]
        GR["Grafana + plugin (systemd, 127.0.0.1:3000)"]
    end
    G -- "INSERT, 127.0.0.1, user ch_generator" --> CH
    GR -- "SELECT, 127.0.0.1, user ch_grafana" --> CH
    U["Инженер"] -- "SSH-туннель -L 3000:localhost:3000" --> GR
```

## Батчи, сжатие и ключ сортировки на практике

Три запроса, которыми я проверял, что схема работает как задумано

Куски по партициям `http_events`. Каждая вставка генератора, то есть раз в 10 секунд, создает новый кусок, а MergeTree сливает куски в фоне:

```bash
clickhouse-client --query "SELECT partition, count() AS parts, formatReadableSize(sum(bytes_on_disk)) AS disk, sum(rows) AS rows FROM system.parts WHERE database = 'service_metrics' AND table = 'http_events' AND active GROUP BY partition ORDER BY partition"
```

```text
2026-11-26	7	129.10 MiB	5540848
2026-11-27	8	239.51 MiB	10268637
2026-11-28	6	119.05 MiB	5098451
```

Партиция 2026-11-26 неполная: заливка истории начинается ровно за двое суток до запуска. В полном дне истории 8 кусков, в текущем дне 6

Сжатие по колонкам. Сравнение колонки `trace_id` до и после смены типа показывает, зачем я ее менял:

```bash
clickhouse-client --query "SELECT name, type, formatReadableSize(data_compressed_bytes) AS compressed, formatReadableSize(data_uncompressed_bytes) AS uncompressed FROM system.columns WHERE database = 'service_metrics' AND table = 'http_events'"
```

```text
ts	DateTime64(3, \'UTC\')	84.42 MiB	155.12 MiB
service	LowCardinality(String)	100.98 KiB	19.46 MiB
endpoint	LowCardinality(String)	104.86 KiB	19.47 MiB
status	UInt16	11.03 MiB	38.78 MiB
duration_ms	UInt32	56.21 MiB	77.56 MiB
trace_id	UUID	311.52 MiB	310.25 MiB
instance	LowCardinality(String)	10.68 MiB	19.47 MiB
```

Сначала `trace_id` был `FixedString(32)` с 32 hex-символами. В случайном hex нет повторов, и такая колонка не сжималась совсем: по замеру на прежних данных 951.57 МиБ сжатых при 948.80 МиБ несжатых. Я сменил тип на `UUID`, который хранит тот же идентификатор в 16 байтах вместо 32. Сжимается он по-прежнему никак (311.52 МиБ при 310.25 МиБ в выводе выше), но каждая строка стала вдвое короче. Абсолютные числа двух замеров сравнивать нельзя: прежний сделан на трех сутках истории, нынешний на двух

Как работает ключ сортировки, видно в `EXPLAIN indexes = 1` для запроса `avg(duration_ms)` по `service = 'search-api'` за последний час. Я взял `avg`, а не `count()`: на `count()` сервер отвечает из метаданных кусков и проекций, и такой план не показывает чтение гранул. Индексы срабатывают по очереди (`Parts` считает активные куски, а не партиции):

- MinMax-индекс по `ts` оставляет 4 куска из 21 и 70 гранул из 2562
- Partition-индекс берет свежую партицию целиком, 4 из 4 кусков и 70 из 70 гранул
- PrimaryKey-индекс по `service` сужает выборку до 14 гранул из 70

```bash
clickhouse-client --query "EXPLAIN indexes = 1 SELECT avg(duration_ms) FROM service_metrics.http_events WHERE service = 'search-api' AND ts >= now() - INTERVAL 1 HOUR"
```

```text
Expression ((Project names + Projection))
  Aggregating
    Expression (Before GROUP BY)
      Expression ((WHERE + Change column names to column identifiers))
        ReadFromMergeTree (service_metrics.http_events)
        Indexes:
          MinMax
            Keys:
              ts
            Condition: (ts in [\'1795867525\', +Inf))
            Parts: 4/21
            Granules: 70/2562
          Partition
            Keys:
              toDate(ts)
            Condition: (toDate(ts) in [20785, +Inf))
            Parts: 4/4
            Granules: 70/70
          PrimaryKey
            Keys:
              service
              ts
            Condition: and((ts in [\'1795867525\', +Inf)), (service in [\'search-api\', \'search-api\']))
            Parts: 4/4
            Granules: 14/70
            Search Algorithm: generic exclusion search
          Ranges: 4
```

## Что было сложно, а что интересно

Самым сложным был подбор версии ClickHouse. Процессор VM - Xeon E5-2630 v2 без AVX2, это видно в выводе `lscpu` выше. В первом варианте работы версия ClickHouse не была закреплена. ClickHouse 26.x из репозитория ставился без единого предупреждения, но сервер падал при первом же старте: `clickhouse-server: trap invalid opcode` в journal и Illegal instruction в логе, а dpkg падал в post-install скрипте с exit status 132, и это выглядело как сломанный пакет. Падение я связываю с отсутствием AVX2, но прямого подтверждения у меня нет: в changelog я точной строки не нашел. А 25.10.3.100 на том же процессоре работает. Решение - закрепить версию в defaults роли, не использовать `state: latest` и поставить пакеты на hold. Закрепить пришлось все три пакета: когда я закрепил только сервер и клиент, apt подтянул `clickhouse-common-static` 26.10 из репозитория и отказался ставить пакеты с `you have held broken packages`

Интереснее всего было смотреть, как ClickHouse сжимает разные колонки. `service` и `endpoint` стоят первыми в ключе сортировки, поэтому внутри куска идут длинными сериями одинаковых значений и ужимаются с 19 МиБ до 101-105 КиБ. `instance` тоже `LowCardinality`, но в пределах сервиса меняется почти от строки к строке и сжимается только до 55%: 10.68 МиБ из 19.47. Выходит, большую часть сжатия дает порядок строк, а не только словарь
