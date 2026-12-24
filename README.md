# ansible-role-network-guard

Роль следит за статическими IPv4-адресами и маршрутами по умолчанию в основной таблице Linux. Она не редактирует YAML Netplan и не проверяет доступность интернета, DNS или SSH.

**Перед включением обеспечьте доступ к консоли VPS.** При восстановлении `netplan apply` применяет всю конфигурацию машины и может оборвать SSH. Автоматического отката нет. Не запускайте одновременно с другим механизмом восстановления. Роль заменяет одноимённые файлы прежнего guard на месте, включая network-guard.timer, network-guard.service, /usr/local/sbin/network-guard и 90-network-guard.conf.

## Требования

- Контроллер с ansible-core 2.16+ (локальный прогон на 2.21.6). Запуск от root через become.
- Целевая среда — Linux с systemd, активным systemd-networkd, Netplan v2 с командой `netplan get`, iproute2 с JSON, /usr/bin/python3 с PyYAML. Пакеты заранее устанавливает оператор. Для опции needrestart нужны /usr/sbin/needrestart, /etc/needrestart/conf.d и Perl.
- Только простые Ethernet-профили с именами реальных интерфейсов. В ручном режиме перечислите **все** профили. Для каждого нужен один статический IPv4 CIDR и один маршрут по умолчанию через шлюз в той же подсети. Используйте разные метрики (0 при отсутствии metric). Допускаются nameservers, optional, renderer networkd и выключенные dhcp4/dhcp6.
- Не подходят DHCP, /31 и /32, gateway4, on-link, шаблоны имён, дополнительные маршруты, заданные IPv6-адреса, мосты, VLAN и policy routing. Не используйте при внешнем управлении маршрутами или наличии других сетевых менеджеров. Роль не выявляет все внешние правила и ручные настройки networkd.
- Поддерживается точный `match.macaddress`, если MAC уникален среди сетевых интерфейсов, а имя профиля, фактическое имя и `set-name` (если задан) совпадают. Проверяются стандартные правила IPv4 local/main/default. Неизвестный формат вывода iproute2 блокирует восстановление.

## Быстрый старт

Из корня вашего Ansible-проекта добавьте роль в каталог `roles/`.

```sh
git submodule add https://github.com/MakStashkevich/ansible-role-network-guard.git roles/ansible-role-network-guard
git add .gitmodules roles/ansible-role-network-guard
```

Закоммитьте изменения в проекте. После клонирования проекта выполните `git submodule update --init --recursive`.

Создайте `guard.yml` рядом с каталогом `roles/`. В inventory укажите группу `vps`.

```yaml
- hosts: vps
  become: true
  gather_facts: false
  serial: 1
  roles:
    - ansible-role-network-guard
```

```sh
ansible-playbook -i inventory.yml guard.yml --check
ansible-playbook -i inventory.yml guard.yml
```

Сначала проверьте результат первой команды. Вторая команда устанавливает скрипт и включает таймер. При необходимости ограничьте запуск одним сервером через `--limit`.

## Настройки

По умолчанию `network_guard_interfaces: auto` читает все Ethernet-профили из Netplan во время установки. Guard сохраняет проверенные адреса, шлюзы и метрики в /etc/network-guard.json. Каждая проверка сверяет их с текущим Netplan. Изменение адресного плана требует нового запуска роли на исправной сети.

При `network_guard_skip_unsupported: true` ошибка проверки сети пропускает установку и оставляет прежние файлы и таймер без изменений. По умолчанию ошибка останавливает play. Явное `network_guard_enabled: false` удаляет защиту для всего хоста. Для общего VPS согласуйте значения во всех проектах, иначе следующий деплой может вернуть защиту.

### Ручной выбор адресов

Замените демонстрационные значения данными из `netplan get`, `ip -4 addr` и `ip -4 route show table main default`.

```yaml
- hosts: vps
  become: true
  gather_facts: false
  serial: 1
  roles:
    - role: ansible-role-network-guard
      network_guard_interfaces:
        ens3:
          address: 192.0.2.2/24
          gateway: 192.0.2.1
          metric: 100
      network_guard_grace_seconds: 10
      network_guard_cooldown_seconds: 300
      network_guard_defer_networkd: false
```

Для второго профиля добавьте на одном уровне с ens3, например, `ens4: {address: 198.51.100.2/24, gateway: 198.51.100.1, metric: 200}`.

Сначала выполните `ansible-playbook -i inventory.yml guard.yml --check`. Проверка читает живую сеть даже в check mode. Установка требует исправного состояния. При ошибке проверки предыдущая установка остаётся на месте. Для применения повторите без --check.

При `network_guard_defer_networkd: true` роль устанавливает проверенный через Perl override для needrestart. Планируйте ручной перезапуск systemd-networkd после обновлений в окно обслуживания. Опция не блокирует перезапуски другими инструментами. Значение false удаляет override.

## Поведение и отключение

Таймер запускается через 90 секунд после загрузки (или сразу при позднем включении), затем через минуту после завершения проверки. Guard берёт неблокирующий flock, сверяет Netplan и состояние интерфейсов. Конфликтующий адрес, неожиданный default, отсутствие линка, ошибка команды или неподдерживаемый профиль останавливают проверку до применения. При пропаже адреса или маршрута guard ждёт 1–60 секунд (по умолчанию 10), повторяет проверку и при сохранении проблемы применяет Netplan. Через 5 секунд проверяет результат. Пауза между началами попыток — минимум 60 секунд, по умолчанию 300, включая неудачные попытки. Метка в /run/network-guard.lock сохраняется до перезагрузки. Сервис ограничен 240 секундами.

```sh
systemctl list-timers network-guard.timer
journalctl -u network-guard.service -n 50
sudo systemctl disable --now network-guard.timer
```

Последняя команда останавливает будущие проверки. Уже выполняющаяся проверка может завершить восстановление. Для удаления запустите `ansible-playbook -i inventory.yml guard.yml -e '{"network_guard_enabled":false}'`. Роль отключит таймер, дождётся завершения сервиса и удалит файлы, включая override. Перед плановым изменением сети отключите роль и обновите ожидаемые параметры перед повторным включением.

## Локальные тесты

Для запуска тестов нужны Make, Perl и Python 3.11+.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install ansible-core PyYAML
make check
```

Запускаются syntax-check, unittest и шесть прогонов Ansible с временными путями. Проверяются операции с файлами, синтаксис Perl, повторная установка и удаление. Системные и сетевые команды подменены. Тесты не подтверждают работу реальных таймеров, совместимость вывода конкретной версии Netplan/iproute2 или восстановление связи на VPS.
