"""Which shell commands and tool calls start, switch or fork a session."""

import time
import unittest

import tests  # noqa: F401 - installs the suite guard before anything else
from orchalyst.starts import Start, read_command, read_tool


WORKER = Start("worker")


def named(name, **more):
    return Start("worker", name=name, **more)


def unfollowed(kind="worker", project="", session=""):
    """What is known of a start in text that cannot be followed."""
    return Start(kind, project, session, unreadable=("command",), repeats=True)


class Table(unittest.TestCase):
    def check(self, *rows):
        """Each row is a command, then the starts it must give. No starts means none."""
        for text, *starts in rows:
            with self.subTest(text):
                self.assertEqual(read_command(text), starts)

    def found(self, *texts):
        """Every text must run `ao spawn --name x` once."""
        self.check(*((text, named("x")) for text in texts))

    def repeated(self, *texts):
        """The same start, where it may run more than once."""
        self.check(*((text, named("x", repeats=True)) for text in texts))

    def not_found(self, *texts):
        self.check(*((text,) for text in texts))


class CommandTests(Table):
    def test_spawn_options(self):
        self.check(
            ("ao spawn", WORKER),
            (
                "ao spawn --project p --agent codex --model gpt-6.3-astra --effort max "
                "--permission auto --name Fix --prompt Go --branch fix/it --json",
                Start("worker", "p", "", "codex", "gpt-6.3-astra", "max", "auto", "Fix"),
            ),
            ("ao spawn --harness codex", Start("worker", agent="codex")),
            ("ao spawn --harness=codex", Start("worker", agent="codex")),
            ("ao spawn --orchestrator p", Start("worker", project="p")),
            ("ao spawn -p p", Start("worker", project="p")),
            ("ao spawn -pp", Start("worker", project="p")),
            ("ao spawn -p=p", Start("worker", project="p")),
            ("ao --project p spawn", Start("worker", project="p")),
            ("ao spawn --kind worker", WORKER),
            ("ao spawn --kind orchestrator", Start("orchestrator")),
            ("ao orchestrator spawn --project p", Start("orchestrator", project="p")),
        )

    def test_options_are_read_the_way_the_command_reads_them(self):
        self.check(
            ("ao spawn --model a --model b", Start("worker", model="b")),
            ("ao spawn --prompt --model --name x", Start("worker", name="x")),
            ("ao spawn --name --help", Start("worker", name="--help")),
            ("ao spawn --name x -- --model b", Start("worker", name="x")),
            ("ao spawn --name", WORKER),
            ("ao spawn --help=false --name x", Start("worker", name="x")),
            ("ao spawn --help=0 --name x", Start("worker", name="x")),
        )

    def test_a_worker_without_a_project(self):
        self.check(
            (
                "ao spawn --standalone --agent codex",
                Start("worker", agent="codex", standalone=True),
            ),
            (
                "AO_PROJECT_ID=other ao spawn --standalone --agent codex",
                Start("worker", agent="codex", standalone=True),
            ),
            ("ao spawn --standalone=false", WORKER),
            ("ao spawn --standalone --project p", Start("worker", project="p")),
            ('ao spawn --standalone --project "$AO_PROJECT_ID"', WORKER),
        )

    def test_switch_and_fork(self):
        self.check(
            ("ao session switch p-1", Start("switch", session="p-1")),
            (
                "ao session switch p-1 codex --model gpt-6.3-astra --effort low --permission auto",
                Start("switch", "", "p-1", "codex", "gpt-6.3-astra", "low", "auto"),
            ),
            ("ao session switch -m opus p-1 codex", Start("switch", session="p-1", agent="codex")),
            ("ao session switch p-1 --force", Start("switch", session="p-1")),
            (
                "ao session switch --from claude codex",
                Start("switch", agent="codex", unreadable=("session",)),
            ),
            ("ao session restore p-1 --effort low", Start("switch", session="p-1", effort="low")),
            ("ao session fork p-1", Start("fork", session="p-1")),
            ("ao session fork p-1 --host demo", Start("fork", session="p-1", host="demo")),
            ("ao --host=demo session fork p-1", Start("fork", session="p-1", host="demo")),
        )

    def test_subagents_and_tasks(self):
        self.check(
            (
                "ao subagent start Review --agent codex --model gpt-6.3-astra --session p-1",
                Start("subagent", "", "p-1", "codex", "gpt-6.3-astra"),
            ),
            ("ao subagent start - --name Review", Start("subagent", name="Review")),
            ("ao task start Fix --worker -p p", Start("worker", project="p")),
        )

    def test_automations(self):
        self.check(
            (
                "ao automation create --project p --harness codex --model gpt-6.3-astra "
                "--effort max --name Nightly --prompt 'ao spawn' --cron '0 3 * * *'",
                Start("automation", "p", "", "codex", "gpt-6.3-astra", "max", "", "Nightly"),
            ),
            ("ao automations create --filter --model -p p", Start("automation", project="p")),
            # The kind says what each run starts.
            ("ao automation create --kind orchestrator", Start("automation")),
            ("ao automation create --kind $K", Start("automation")),
            ("ao automation update a-1 --model m", Start("automation", model="m")),
            ("ao automation update --harness '' a-1", Start("automation")),
            ("ao automations update a-1 --effort $E", Start("automation", unreadable=("effort",))),
            ("ao automation create 'x", unfollowed("automation")),
        )

    def test_reviews(self):
        self.check(
            ("ao review trigger", Start("review")),
            (
                "ao review trigger p-1 --agent codex --model gpt-6.3-astra --effort max --rerun",
                Start("review", "", "p-1", "codex", "gpt-6.3-astra", "max"),
            ),
            ("ao review restart --pr 5 --session p-1", Start("review", session="p-1")),
            ("ao review execute --harness $A", Start("review", unreadable=("agent",))),
            ("AO_SESSION_ID=p-2 ao review trigger", Start("review", unreadable=("session",))),
        )

    def test_commands_that_start_nothing(self):
        self.not_found(
            "",
            "ao",
            "ao --version",
            "ao spawn --help",
            "ao spawn -h",
            "ao spawn --project p --help=true",
            "ao help spawn",
            "ao --help spawn",
            "ao session list",
            "ao session switch p-1 codex --dry-run",
            "ao session fork p-1 --check",
            "ao session restore p-1",
            "ao subagent list",
            "ao task start Fix",
            "ao task start Fix --worker=false",
            "ao automation create --dry-run",
            "ao automation update a-1 --enabled=false --name Nightly --cron '0 3 * * *'",
            "ao automation run a-1",
            "ao automations list",
            "ao review ls",
            "ao review cancel p-1",
            "ao review submit p-1",
            "ao review trigger --help",
            "ao review trigger p-1 --dry-run",
            "ao send --session p-1 --message spawn",
            "ao spawner",
            "aoc spawn",
        )


class PositionTests(Table):
    def test_found_wherever_the_shell_runs_it(self):
        self.found(
            "cd /srv && ao spawn --name x",
            "cd /srv; ao spawn --name x",
            "cd /srv\nao spawn --name x\nls",
            "ls || ao spawn --name x",
            "ao spawn --name x &",
            "ao spawn --name x&",
            "ao spawn --name x | tail -5",
            "yes | ao spawn --name x",
            "yes |\n  ao spawn --name x",
            "(cd /srv && ao spawn --name x)",
            "{ ao spawn --name x; } 2>&1",
            "if ao spawn --name x; then ls; fi",
            "if ls; then ao spawn --name x; else ls; fi",
            "ls || { ! ao spawn --name x; }",
            "start() { ao spawn --name x; }\nstart",
            "function start { ao spawn --name x; }\nstart",
            "time { ao spawn --name x; }",
            "coproc { ao spawn --name x; }",
            "case $1 in\n  go) ao spawn --name x ;;\n  (stop | halt) ls ;;\nesac",
            "if ls; then case $1 in *) ls ;; esac; fi; ao spawn --name x",
            "function start { case $1 in go) ao spawn --name x ;; esac; }\nstart go",
            "time case $1 in go) ao spawn --name x ;; esac",
            "[[ $a =~ ^(a|b)$ ]] && ao spawn --name x",
            "diff <(ao spawn --name x) log",
            "ls > >(ao spawn --name x)",
            "((n++)); ao spawn --name x",
            "((ls); ao spawn --name x)",
            "{ (ao spawn --name x); }",
            "case $1\nin go) ao spawn --name x ;; esac",
            "case $1 # what to do\n\nin go) ao spawn --name x ;; esac",
        )

    def test_quotes_redirections_and_line_breaks_inside_it(self):
        self.found(
            "'ao' \"spawn\" --name x",
            "ao spa\\wn --na'me' \"x\"",
            "ao \\\n  spawn \\\n  --name x",
            "ao spawn --name x > log 2>&1",
            "ao spawn >log --name x",
            "ao spawn 2>/dev/null --name x",
            "ao spawn &> log --name x",
            "ao spawn < /dev/null --name x",
            "> log ao spawn --name x",
        )
        self.check(
            ("ao spawn --name 'Fix it'", named("Fix it")),
            ('ao spawn --name "Fix \\"it\\""', named('Fix "it"')),
            ("ao spawn --name Fix\\ it", named("Fix it")),
            ("ao spawn --name $'it\\'s\\n\\d'", named("it's\n\\d")),
            ("ao spawn --name $'a\\x2db'", Start("worker", name="a", unreadable=("name",))),
            ("ao spawn --name a#b", named("a#b")),
            ("ao spawn --name { --model m", Start("worker", model="m", name="{")),
            ("ao spawn --model ''", WORKER),
            ("ao session fork {fd}>log p-1", Start("fork", session="p-1")),
            ("ao session fork {fd} > log", Start("fork", session="{fd}")),
        )

    def test_found_behind_what_runs_it(self):
        self.found(
            "/usr/local/bin/ao spawn --name x",
            "~/bin/ao spawn --name x",
            "ao.exe spawn --name x",
            "'C:\\Program Files\\Orchestrator\\ao.exe' spawn --name x",
            "A=1 B='2 3' ao spawn --name x",
            "env A=1 ao spawn --name x",
            "env -i -u A B=2 /usr/bin/ao spawn --name x",
            "timeout 60 ao spawn --name x",
            "timeout -k 5 --signal=INT 1m ao spawn --name x",
            "nohup ao spawn --name x > log &",
            "time -p ao spawn --name x",
            "exec ao spawn --name x",
            "command ao spawn --name x",
            "nice -n 5 ao spawn --name x",
            "stdbuf -oL ao spawn --name x",
            "setsid ao spawn --name x",
            "sudo -n -u me ao spawn --name x",
            "flock /tmp/lock ao spawn --name x",
            "nohup env A=1 timeout 5 ao spawn --name x",
            "timeout --signal KILL --kill-after 5 60 ao spawn --name x",
            "env --unset A --chdir /tmp ao spawn --name x",
            "nice --adjustment 5 ao spawn --name x",
            "nice -n -5 ao spawn --name x",
            "stdbuf --output L ao spawn --name x",
            "flock --timeout 5 /tmp/ao ao spawn --name x",
            "flock -n /tmp/git ao spawn --name x",
            "sudo -u git ao spawn --name x",
            "sudo --shell ao spawn --name x",
            "sudo --us git ao spawn --name x",
            "flock --wait 5 /tmp/git ao spawn --name x",
            "env -iC /srv/git ao spawn --name x",
            "env --chdir=/srv/git ao spawn --name x",
            "timeout --foreground 60 ao spawn --name x",
            "setsid --wait ao spawn --name x",
            "A[0]=1 B[$i]=2 ao spawn --name x",
        )

    def test_found_behind_a_variable_or_a_helper(self):
        self.repeated(
            "$DRY_RUN ao spawn --name x",
            "${DRY:+echo} ao spawn --name x",
            "T='timeout 60'; $T ao spawn --name x",
            'before=(nice -n 5); "${before[@]}" ao spawn --name x',
            'run() { echo "+ $*"; "$@"; }\nrun ao spawn --name x',
            "retry 3 ao spawn --name x",
            'bash -c "$BEFORE ao spawn --name x"',
            "retry 3 bash -c 'ao spawn --name x'",
        )
        self.found(
            'T=60; timeout "$T" ao spawn --name x',
            "timeout 60 $AO spawn --name x",
            "sudo -u me $AO spawn --name x",
            "flock /tmp/lock $AO spawn --name x",
        )

    def test_found_in_a_command_given_as_one_word(self):
        self.found(
            "env -S 'ao spawn --name x'",
            "flock /tmp/lock -c 'ao spawn --name x'",
            "su me -c 'ao spawn --name x'",
            "su -c 'ao spawn --name x' me",
            "su --shell /bin/sh me -c 'ao spawn --name x'",
            "script -qc 'ao spawn --name x' log",
            "script -q /dev/null -c 'ao spawn --name x'",
            "script --log-timing times log -c 'ao spawn --name x'",
            "su me -c 'A=1 ao spawn --name x'",
            "env A='2 3' $AO spawn --name x",
        )
        self.repeated(
            "trap 'ao spawn --name x' EXIT",
            "watch -n 5 'ao spawn --name x'",
            "trap 'A=1; ao spawn --name x' EXIT",
        )
        self.not_found(
            "timeout 60 python3 check.py 'ao spawn --name x'",
            "trap 'echo ao spawn --name x' EXIT",
            "env NOTE='first ls; ao spawn --name x' python3 check.py",
        )

    def test_words_that_find_adds(self):
        name = Start("worker", unreadable=("name",), repeats=True)
        session = Start("switch", unreadable=("session",), repeats=True)
        self.check(
            ("find . -name '*.md' -exec ao spawn --name {} \\;", name),
            ("find . -exec sh -c 'ao spawn --name \"$1\"' _ {} \\;", name),
            ("find . -exec ao session switch {} ';'", session),
        )

    def test_words_that_xargs_adds(self):
        name = Start("worker", unreadable=("name",), repeats=True)
        fork = Start("fork", unreadable=("session",), repeats=True)
        self.check(
            (
                "ls | xargs -n1 ao spawn --project p --prompt",
                Start("worker", project="p", repeats=True),
            ),
            ("ls | xargs ao spawn --name", name),
            (
                "ls | xargs -0 -P 2 ao spawn --project p",
                Start("worker", project="p", unreadable=("command",), repeats=True),
            ),
            (
                "ls | xargs -I{} ao spawn --name 'Fix {}' --model m",
                Start("worker", model="m", name="Fix ", unreadable=("name",), repeats=True),
            ),
            ("ls | xargs -0I % ao session fork %", fork),
            ("ls | xargs --max-args 1 --max-procs 4 ao spawn --name", name),
            ("ls | xargs --max-lines ao spawn --name", name),
            ("ls | xargs --replace=% ao session fork %", fork),
            ("ls | xargs -i ao session fork {}", fork),
            ("ls | xargs grep 'ao spawn'",),
        )
        self.repeated("ls | xargs -I{} bash -c 'ao spawn --name x' _ {}")

    def test_several_starts(self):
        self.check(
            (
                "ao spawn --name a && ao session fork p-1; ao subagent start b",
                named("a"),
                Start("fork", session="p-1"),
                Start("subagent"),
            ),
            ("ao spawn --name a &\nao spawn --name b &\nwait", named("a"), named("b")),
            ("ao spawn --name a | ao spawn --name b", named("a"), named("b")),
        )

    def test_not_found_where_the_words_are_only_text(self):
        self.not_found(
            "echo ao spawn --name x",
            "echo 'ao spawn --name x'",
            'echo "To start one: ao spawn --name x"',
            "ao send --session p-1 --message 'Never run ao spawn; ask first'",
            "git commit -m 'docs: explain ao spawn'",
            "grep -rn 'ao spawn' docs",
            "grep -rn ao spawn",
            "# ao spawn --name x",
            "ls # then ao spawn --name x",
            "ls;# ao spawn --name x",
            "for word in ao spawn; do echo $word; done",
            "case $1\nin go) echo 'ao spawn' ;; esac",
            "start='ao spawn --name x'",
            "command -v ao",
            "timeout 5 echo ao spawn",
            "timeout -v 5 echo ao spawn",
            "timeout --foreground 5 grep -rn 'ao spawn' docs",
            "ls | xargs -0 grep -n 'ao spawn'",
            "ls | xargs -I{} echo ao spawn --name {}",
            "ssh demo ao spawn --name x",
            "timeout 5 ssh demo ao spawn --name x",
            "man ao spawn",
            "printf '%s ' ao spawn",
            "git log --grep ao spawn",
            "ao send --message ao spawn",
            "$RUN git commit -m ao spawn",
        )

    def test_a_prompt_that_mentions_a_start(self):
        self.found(
            "ao spawn --name x --prompt 'Use ao spawn --model m; ao session fork p-1'",
            'ao spawn --name x --prompt "Do not run: ao spawn --model m"',
        )


class ExpansionTests(Table):
    def test_found_inside_an_expansion(self):
        self.found(
            "id=$(ao spawn --name x)",
            'id="$(cd /srv && ao spawn --name x | jq -r .id)"',
            "echo `ao spawn --name x`",
            'echo "started `ao spawn --name x`"',
            'echo "${id:-$(ao spawn --name x)}"',
            'echo "$(echo "$(ao spawn --name x)")"',
            "echo $( (ao spawn --name x) )",
            "echo $((ao spawn --name x) | tail -1)",
            "echo $((1 + $(ao spawn --name x)))",
            "((n += `ao spawn --name x`))",
            "echo $(case $1 in go) ao spawn --name x ;; esac)",
            "started=($(ao spawn --name x))",
        )

    def test_not_found_where_an_expansion_is_only_text(self):
        self.not_found(
            "echo '$(ao spawn)'",
            "echo '`ao spawn`'",
            'echo "\\$(ao spawn)"',
            'echo "\\`ao spawn\\`"',
            "echo $((1 << 2)) \"${a#* }\" '${b}' $'it\\'s ao spawn'",
        )

    def test_expansions_that_do_not_matter(self):
        self.found(
            'ao spawn --name x --prompt "$(cat brief.md)"',
            "ao spawn --name x --prompt \"$PROMPT\" --branch fix/$ID",
            "ao spawn --name x --prompt `cat brief.md`",
            "ao spawn --name x --issue $((n + 1))",
            "ao spawn --name x > $LOG",
            "$AO spawn --name x",
            '"${AO:-ao}" spawn --name x',
            '"$HOME/bin/ao" spawn --name x',
            "$(command -v ao) spawn --name x",
        )

    def test_values_that_are_not_written_out(self):
        self.check(
            ('ao spawn --model "$M"', Start("worker", unreadable=("model",))),
            ("ao spawn --model=$M", Start("worker", unreadable=("model",))),
            ("ao spawn --model ${M:-opus}", Start("worker", unreadable=("model",))),
            ('ao spawn --model "$(cat model)"', Start("worker", unreadable=("model",))),
            ("ao spawn --model `cat model`", Start("worker", unreadable=("model",))),
            ("ao spawn --effort <(cat effort)", Start("worker", unreadable=("effort",))),
            ("ao spawn -p$P --kind $K", Start("worker", unreadable=("kind", "project"))),
            (
                'ao spawn --permission "$B" --agent "$A" --effort high',
                Start("worker", effort="high", unreadable=("agent", "approval")),
            ),
            (
                'ao session switch "$ID" codex --host $H',
                Start("switch", agent="codex", unreadable=("session", "host")),
            ),
            ("ao session switch $ID", Start("switch", unreadable=("session",))),
            ('ao session fork "$ID"', Start("fork", unreadable=("session",))),
            ('ao subagent start "$BRIEF"', Start("subagent")),
        )

    def test_only_a_name_keeps_its_readable_beginning(self):
        """That of a project, a session or a machine would name another one."""
        unclear = Start("worker", unreadable=("command",))
        self.check(
            (
                'ao spawn --name "Review: PR $N, again"',
                Start("worker", name="Review: PR ", unreadable=("name",)),
            ),
            ("ao spawn --project p$P --model m", Start("worker", model="m", unreadable=("project",))),
            ("ao session fork p-$N", Start("fork", unreadable=("session",))),
            ("ao spawn --project p$P $OPTIONS", unclear),
            ("ao spawn --host demo$H $OPTIONS", unclear),
        )

    def test_this_project_and_this_session(self):
        self.check(
            ('ao spawn --project "$AO_PROJECT_ID"', WORKER),
            ("ao spawn -p ${AO_PROJECT_ID}", WORKER),
            ("ao session fork $AO_SESSION_ID", Start("fork")),
            ("ao spawn --project $AO_SESSION_ID", Start("worker", unreadable=("project",))),
            ("ao spawn --project x$AO_PROJECT_ID", Start("worker", unreadable=("project",))),
        )

    def test_options_that_are_not_written_out(self):
        unclear = Start("worker", project="p", unreadable=("command",))
        self.check(
            ("ao spawn --project p $OPTIONS", unclear),
            ('ao spawn --project p "${options[@]}"', unclear),
            ('ao spawn --project p "$@" --model $M', unclear),
            ("ao spawn --project p --$OPTION x", unclear),
            ("ao spawn --project p $(options)", unclear),
            ("ao $OPTIONS spawn --project p", unclear),
            ('ao session switch "$@"', Start("switch", unreadable=("command",))),
            ('ao subagent start "$@"', Start("subagent", unreadable=("command",))),
            ('ao subagent start Fix "$2"', Start("subagent", unreadable=("command",))),
            # These start something only with some options, which can be among the hidden ones.
            (
                "ao session restore p-1 $OPTIONS",
                Start("switch", session="p-1", unreadable=("command",)),
            ),
            (
                'ao automation update a-1 ${M:+--model "$M"}',
                Start("automation", unreadable=("command",)),
            ),
            ("ao task start Fix $OPTIONS", Start("worker", unreadable=("command",))),
        )

    def test_a_command_that_is_not_written_out_is_not_a_start(self):
        self.not_found('ao "$@"', "ao $COMMAND --model m", '"$@"', "$RUN", "$AO status")


class VariableTests(Table):
    def test_a_start_that_is_kept_in_a_variable(self):
        unclear = unfollowed()
        self.check(
            ("start='ao spawn --model m'\n$start --name a\n$start --name b", unclear, unclear),
            ("start='ao spawn'; eval \"$start --name x\"", unclear),
            ("start='cd /srv\nao spawn --name x'; bash -c \"$start\"", unclear),
            ("start='echo \"ao spawn\" | bash'; eval \"$start\"", unclear),
            ("export start='ao spawn'; timeout 60 $start --name x", unclear),
            ("start='ao spawn'; T='timeout 60'; $T $start --name x", unclear),
            ("rest='60 ao spawn'; timeout $rest --name x", unclear),
            ("rest='me ao spawn'; sudo -u $rest --name x", unclear),
            ("rest='me ao spawn'; sudo -u$rest --name x", unclear),
            ("EXE=.exe; ao$EXE spawn --name x", unclear),
            ("start='ao spawn'; T=; $T $start --name x", unclear),
            ("start='ao spawn'; T=$(limit); $T $start --name x", unclear),
            ("start='ao spawn'; $T $start --name x", unclear),
            ("start='ao spawn'; again=\"$start --name x\"; $again", unclear),
            ("start=ao; start=\"$start spawn\"; $start", unclear),
            ("start='ao session'; $start switch p-1", unfollowed("switch", session="p-1")),
            ("for start in ls 'ao spawn --name x'; do $start; done", unclear),
            ("alias start='ao spawn --model m'\nstart --name x", unclear),
            ("start=$(cat <<'EOF'\nao spawn --name x\nEOF\n)\nbash -c \"$start\"", unclear),
        )

    def test_a_start_that_is_kept_in_an_array(self):
        unclear = unfollowed()
        self.check(
            ('start=(ao spawn\n  --name x)\n"${start[@]}" --model m', unclear),
            ('options=(spawn --name "a b"); ao "${options[@]}"', unclear),
            ("options=(spawn); options+=(--name x); ao ${options[*]}", unclear),
            ('all=("ao spawn" ls); for one in "${all[@]}"; do eval "$one"; done', unclear),
            ('all=(ls "ao spawn"); ${all[1]}', unclear),
        )

    def test_a_part_of_the_command_that_is_kept_in_a_variable(self):
        unclear = unfollowed()
        switch = unfollowed("switch", session="p-1")
        self.check(
            ("verb=spawn; ao $verb --name x", unclear),
            ("verb=spawn; ao --project p $OPTIONS $verb", unfollowed(project="p")),
            ("verb=spawn; ao $verb --project p$P", unclear),
            ("verb=switch; ao session $verb p-1 codex", switch),
            ("group=session; ao $group switch p-1", switch),
            ("group=session; verb=switch; ao $group $verb p-1", switch),
            ("for verb in list switch; do ao session $verb p-1; done", switch),
            (
                "action=session.fork; ao call \"$action\" --input '{}'",
                unfollowed("fork"),
            ),
            ("verb=fork; ao call session.$verb", unfollowed("fork")),
        )

    def test_a_start_that_is_given_to_a_function(self):
        unclear = unfollowed()
        self.check(
            ('start() { ao "$@"; }; start spawn --name x', unclear),
            ('function start { ao "$@"; }\nstart spawn', unclear),
            ('main() { start spawn; }; start() { ao "$@"; }; main', unclear),
            ('start() { verb=$1; shift; ao "$verb" "$@"; }; start spawn --name x', unclear),
            ("run() { bash -c \"$1\"; }; run 'ao spawn --name x'", unclear),
            ('set -- spawn --name x; ao "$@"', unclear),
            ('set -- ao spawn; "$@" --model m', unclear),
            ('set -- ao spawn; $T "$@" --model m', unclear),
            ("if a; then function run { eval \"$1\"; }; run 'ao spawn'; fi", unclear),
            ("if a; then { run() { eval \"$1\"; }; run 'ao spawn'; }; fi", unclear),
        )

    def test_every_kind_of_start_that_a_variable_gives(self):
        review = unfollowed("review")
        worker = unfollowed()
        self.check(
            ("c='ao review trigger; ao spawn; ao spawn'; eval \"$c\"", review, worker),
            ('r() { ao "$@"; }; r review trigger; r spawn --name x', review, worker),
            ("c='review trigger'; ao $c; c=spawn; ao $c", review, worker, review, worker),
        )

    def test_the_program_that_is_kept_in_a_variable(self):
        self.found(
            "AO=ao; $AO spawn --name x",
            'AO=/usr/bin/ao; "$AO" spawn --name x',
            "AO=$(command -v ao); $AO spawn --name x",
        )
        unclear = unfollowed()
        self.check(
            ("AO='ao --project other'; $AO spawn --name x", unfollowed(project="other")),
            ("AO='timeout 60 ao'; $AO spawn --name x", unclear),
        )

    def test_a_project_or_session_that_the_command_changes(self):
        project = Start("worker", unreadable=("project",))
        self.check(
            ('AO_PROJECT_ID=other; ao spawn --project "$AO_PROJECT_ID"', project),
            ("AO_PROJECT_ID=other ao spawn", project),
            ("export AO_PROJECT_ID=other; ao spawn", project),
            ("AO_PROJECT_ID=other bash -c 'ao spawn'", project),
            ("env AO_PROJECT_ID=other ao spawn", project),
            ("timeout 60 env -u AO_PROJECT_ID ao spawn", project),
            ("unset AO_PROJECT_ID; ao spawn", project),
            ("AO_SESSION_ID=p-2 ao subagent start Fix", Start("subagent", unreadable=("session",))),
            (
                'AO_SESSION_ID=p-2; ao session fork "$AO_SESSION_ID"',
                Start("fork", unreadable=("session",)),
            ),
        )
        again = Start("worker", unreadable=("project",), repeats=True)
        self.check(
            ("for AO_PROJECT_ID in p q; do ao spawn; done", again),
            ("while read -r AO_PROJECT_ID; do ao spawn; done < projects", again),
        )
        self.check(
            ("AO_PROJECT_ID=other ao spawn --project p", Start("worker", project="p")),
            ("AO_PROJECT_ID=other ao subagent start Fix", Start("subagent")),
            ("AO_SESSION_ID=p-2 ao spawn", WORKER),
            ("AO_SESSION_ID=p-2 ao session fork p-1", Start("fork", session="p-1")),
            ("export AO_PROJECT_ID; ao spawn", WORKER),
            ('echo "AO_PROJECT_ID=$AO_PROJECT_ID"; printenv AO_PROJECT_ID; ao spawn', WORKER),
        )

    def test_not_found_where_a_variable_is_only_text(self):
        self.not_found(
            "note='ao spawn --name x'; echo \"$note\"",
            "note='ao spawn --name x'; ao report --checkpoint --note \"$note\"",
            "note='ao spawn --name x'; $AO report --note \"$note\"",
            "note='ao spawn --name x'; $PY check.py \"$note\"",
            "note='ao spawn --name x'; timeout 60 python3 check.py \"$note\"",
            "note='ao spawn --name x'; CHECK='python3 check.py'; $CHECK \"$note\"",
            "note='ao spawn --name x'; $CHECK \"$note\"",
            "note='ao spawn --name x'; CHECK=$(command -v check); $CHECK \"$note\"",
            "try() { $CHECK \"$1\"; }; CHECK='python3 check.py'; try 'ao spawn --name x'",
            "for text in 'ao spawn --name x' ls; do python3 check.py \"$text\"; done",
            "text=(ao spawn --name x); echo \"${text[@]}\"",
            "run() { \"$@\"; }; run git commit -m 'ao spawn --name x is refused'",
            "say() { echo \"$1\"; }; say 'ao spawn --name x'",
            "git='git -C /srv'; $git commit -m \"$(cat <<'EOF'\nao spawn --name x\nEOF\n)\"",
            "PY=python3\ncat > brief.md <<'EOF'\nao spawn --name x\nEOF\n$PY check.py brief.md",
            "PY=python3; $PY - <<'EOF'\nprint('ao spawn --name x')\nEOF",
            "eval \"$(ssh-agent -s)\"; gh pr create --body 'ao spawn --name x works'",
            "for one in a b; do ao session get $one; done; echo 'ao spawn --name x'",
            "verb=list; ao session $verb; echo ao session switch p-1",
            "docs=docs; grep -rn 'ao spawn' $docs",
            'a=$b; b=$a; $a; $b; c="$c $c"; $c',
        )


class CallTests(Table):
    def test_actions_that_start_something(self):
        self.check(
            (
                "ao call session.spawn --input '"
                '{"projectId": "p", "harness": "codex", "model": "gpt-6.3-astra", "effort": "max", '
                '"approvalMode": "auto", "displayName": "Fix", "prompt": "ao spawn"}\'',
                Start("worker", "p", "", "codex", "gpt-6.3-astra", "max", "auto", "Fix"),
            ),
            (
                """ao call session.spawn --input '{"projectId":"p","kind":"orchestrator"}'""",
                Start("orchestrator", project="p"),
            ),
            (
                """ao call session.spawn --input '{"kind":"subagent","parentSessionId":"p-1"}'""",
                Start("subagent", session="p-1"),
            ),
            (
                """ao call orchestrator.spawn --input='{"projectId":"p"}' --json""",
                Start("orchestrator", project="p"),
            ),
            (
                """ao call project.orchestrator.ensure-chat --input '{"id":"p"}'""",
                Start("orchestrator", project="p"),
            ),
            (
                """ao call orchestrator.delegate --input '{"agent":"codex","effort":null}'""",
                Start("worker", agent="codex"),
            ),
            (
                """ao call session.fork --input '{"sessionId":"p-1"}' --host demo""",
                Start("fork", session="p-1", host="demo"),
            ),
            (
                "ao call session.switch-agent --input '"
                '{"sessionId": "p-1", "targetHarness": "codex", "permissionMode": "auto"}\'',
                Start("switch", session="p-1", agent="codex", approval="auto"),
            ),
            (
                """ao call chat.session.fresh --input '{"sessionId":"p-1","model":"opus"}'""",
                Start("switch", session="p-1", model="opus"),
            ),
            (
                """ao call session.restore --input '{"sessionId":"p-1","effort":"low"}'""",
                Start("switch", session="p-1", effort="low"),
            ),
            ("ao call session.spawn", WORKER),
            (
                "ao call automation.create --input '"
                '{"projectId": "p", "kind": "orchestrator", "harness": "codex", "model": "m", '
                '"effort": "max", "displayName": "Nightly"}\'',
                Start("automation", "p", "", "codex", "m", "max", "", "Nightly"),
            ),
            (
                """ao call automation.update --input '{"automationId":"a-1","model":"m"}'""",
                Start("automation", model="m"),
            ),
            (
                "ao call review.trigger --input '"
                '{"sessionId": "p-1", "harness": "codex", '
                '"agentConfig": {"model": "m", "effort": "max"}}\'',
                Start("review", "", "p-1", "codex", "m", "max"),
            ),
            (
                """ao call session.spawn --input '{"agentConfig": {"model": "m"}}'""",
                WORKER,
            ),
        )

    def test_input_that_the_command_reads(self):
        fork = Start("fork", session="p-1")
        self.check(
            ("""echo '{"sessionId":"p-1"}' | ao call session.fork --input -""", fork),
            ('echo "{\\"sessionId\\":\\"p-1\\"}" | ao call session.fork --input -', fork),
            ("""echo -n '{"sessionId":"p-1"}' |\n  ao call session.fork --input - | cat""", fork),
            ("""ao call session.fork --input - <<< '{"sessionId":"p-1"}'""", fork),
            ("""ao call session.fork --input - <<EOF\n{\n  "sessionId": "p-1"\n}\nEOF""", fork),
            ("""cat <<EOF | ao call session.fork --input -\n{"sessionId": "p-1"}\nEOF""", fork),
            ("""printf '%s' '{"sessionId":"p-1"}' | ao call session.fork --input -""", fork),
            (
                """ao call session.fork --input "$(cat <<'EOF'\n{"sessionId":"p-1"}\nEOF\n)\"""",
                fork,
            ),
            (
                "ao call session.spawn --input - <<EOF\n"
                '{"model": "m", "prompt": "Fix the \\"save\\" button"}\nEOF',
                Start("worker", model="m"),
            ),
        )

    def test_input_that_is_not_written_out(self):
        unclear = Start("worker", unreadable=("command",))
        self.check(
            (
                'echo "{\\"projectId\\":\\"$P\\",\\"model\\":\\"m\\"}" |'
                " ao call session.spawn --input -",
                Start("worker", model="m", unreadable=("project",)),
            ),
            (
                'ao call session.spawn --input "{\\"projectId\\":\\"$AO_PROJECT_ID\\"}"',
                WORKER,
            ),
            ('ao call session.spawn --input "$INPUT"', unclear),
            ("ao call session.spawn --input - < input.json", unclear),
            ("ao call session.spawn --input -", unclear),
            ("ao call session.spawn $OPTIONS", unclear),
            ("jq -n '{}' | ao call session.spawn --input -", unclear),
            ("echo '{}' > input.json; ao call session.spawn --input -", unclear),
            ("echo '{}' || ao call session.spawn --input -", unclear),
            ("ao call session.spawn --input '{\"model\": }'", unclear),
            ("ao call session.spawn --input '[]'", unclear),
            (
                "ao call session.spawn --input '{\"model\": 5}'",
                Start("worker", unreadable=("model",)),
            ),
            (
                'ao call session.spawn --input "{\\"model\\": $M, \\"prompt\\": $(jq . brief)}"',
                Start("worker", unreadable=("model",)),
            ),
            (
                "ao call session.spawn --input - <<EOF\n"
                '{"model": "m", "prompt": $(jq -Rs . brief)}\nEOF',
                Start("worker", model="m"),
            ),
            ('ao call session.spawn --input "{$MODEL}"', unclear),
            (
                'ao call automation.update --input "$INPUT"',
                Start("automation", unreadable=("command",)),
            ),
            (
                'ao call review.trigger --input "{\\"agentConfig\\": $CONFIG}"',
                Start("review", unreadable=("model", "effort")),
            ),
        )

    def test_calls_that_start_nothing(self):
        self.not_found(
            "ao call",
            "ao call session.list --input '{\"projectId\":\"p\"}'",
            "ao call session.spawn --help",
            "ao call session.spawn --dry-run --input '{}'",
            "ao call session.restore --input '{\"sessionId\":\"p-1\"}'",
            """ao call automation.update --input '{"automationId":"a-1","model":null}'""",
            """ao call automation.run --input '{"automationId":"a-1"}'""",
            "ao call session.send --input '{\"message\":\"ao call session.spawn\"}'",
            "echo session.spawn | ao call session.list --input -",
            'ao call "$ACTION" --input "$INPUT"',
        )


class ConfigTests(Table):
    """Commands that change what a start is judged by."""

    def test_changes_to_a_project(self):
        texts = (
            "ao project set-config p --worker-agent codex --model m --permission auto",
            "ao project set-config --env A=B --agent-rules 'Use ao spawn' p",
            'ao project set-config p --config-json "$(cat config.json)"',
            'ao orchestrator set-config p --orchestrator-rules "$RULES"',
            """ao call project.configure --input '{"id":"p","config":{"env":{"A":"B"}}}'""",
            """ao call project.update --input '{"id":"p","name":"P"}'""",
            "orchalyst setup p --apply",
            "orchalyst setup --orchestrator --effort max --worker --reset p --align-idle --apply",
            '~/.local/bin/orchalyst restore p "$BACKUP" --apply',
            'orchalyst allow p --agent codex --model "$M" --effort max --reason "ao spawn"',
            "timeout 60 orchalyst setup p --apply | tail -5",
        )
        self.check(*((text, Start("config", project="p")) for text in texts))

    def test_the_project_of_a_change(self):
        hidden = Start("config", unreadable=("project",))
        self.check(
            ('orchalyst setup "$AO_PROJECT_ID" --apply', Start("config")),
            ("AO_PROJECT_ID=q; orchalyst setup $AO_PROJECT_ID --apply", hidden),
            ('orchalyst setup "$P" --only $M --apply', hidden),
            ('orchalyst restore "$P" "$BACKUP" --apply', hidden),
            ("orchalyst allow $P --agent codex", hidden),
            ('ao project set-config "$P" --model "$M"', hidden),
            ('echo "{\\"id\\":\\"$P\\"}" | ao call project.configure --input -', hidden),
            ("ao project set-config p --host demo", Start("config", project="p", host="demo")),
        )
        self.check(
            ("python3 -m orchalyst setup p --apply", Start("config", project="p", repeats=True)),
            (
                "for p in p q; do orchalyst setup $p --apply; done",
                Start("config", unreadable=("project",), repeats=True),
            ),
        )

    def test_a_change_that_is_not_written_out(self):
        self.check(
            (
                'ao call project.configure --input "$INPUT"',
                Start("config", unreadable=("command",)),
            ),
            (
                "orchalyst setup p $OPTIONS",
                Start("config", project="p", unreadable=("command",)),
            ),
            ("ao project set-config p 'x", unfollowed("config")),
            (
                "c='orchalyst allow p; ao spawn'; eval \"$c\"",
                unfollowed("config", "p"),
                unfollowed(),
            ),
        )

    def test_changes_and_starts_keep_their_order(self):
        config = Start("config", project="p")
        self.check(
            ("orchalyst allow p --reason Yes && ao spawn --name x", config, named("x")),
            ("ao spawn --name x; ao project set-config p --model m", named("x"), config),
        )

    def test_commands_that_change_nothing(self):
        self.not_found(
            "orchalyst",
            "orchalyst setup p",
            "orchalyst setup p --only opus --orchestrator --reset",
            "orchalyst setup p --apply --help",
            "orchalyst restore p backup.json",
            "orchalyst allow -h",
            "orchalyst check p",
            "orchalyst config --project p --only opus",
            "orchalyst clear-pending p --apply",
            "orchalyst answer p later",
            "ao project set-config --help",
            "ao project set-config p --dry-run",
            "ao project get p",
            "ao orchestrator pause p",
            "ao call project.get --input '{\"id\":\"p\"}'",
            "echo orchalyst setup p --apply",
            "git commit -m 'Run orchalyst setup p --apply'",
            "cat > notes.md <<'EOF'\norchalyst allow p\nEOF",
            "ao send --message 'ao project set-config p'",
        )

    def test_a_folder_with_the_name_of_the_command(self):
        self.repeated("run_in ~/orchalyst ao spawn --name x")
        self.found("mkdir orchalyst; ao spawn --name x")


class HeredocTests(Table):
    def test_a_heredoc_body_is_text(self):
        self.not_found(
            "cat <<EOF\nao spawn --name x\nEOF",
            "cat > notes.md <<'EOF'\n$(ao spawn --name x)\nEOF\nls",
            "cat <<\\EOF\n`ao spawn`\nEOF",
            "cat <<-EOF\n\tao spawn --name x\n\tEOF\nls",
            "cat <<EOF\n\\$(ao spawn)\nEOF",
            "cat <<EOF\nIt's ao spawn\n EOF\nEOF",
            "cat <<A <<'B' && ls\nao spawn\nA\nao spawn\nB",
            "cat <<EOF\nao spawn --name x",
            "cat <<< 'ao spawn'",
            'ao send --message "$(cat <<\'EOF\'\nDon\'t run "ao spawn" (yet)\nEOF\n)"',
            'ao send --message "$(cat <<\'EOF\'\nao spawn\nEOF)"',
            "python3 - <<'EOF'\nprint('ao spawn')\nEOF",
            "(cat <<EOF\nEOF (ao spawn)\nEOF\n)",
        )

    def test_found_around_a_heredoc(self):
        self.found(
            "cat <<EOF\ntext\nEOF\nao spawn --name x",
            "cat <<'EOF' > brief.md && ao spawn --name x\nIt's text\nEOF",
            "cat <<EOF\n$(ao spawn --name x)\nEOF",
            "cat <<EOF\n`ao spawn --name x`\nEOF",
            "cat <<-'END'\n\ttext\n\tEND\nao spawn --name x",
            "cat <<''\ntext\n\nao spawn --name x",
            "ao spawn --name x --prompt \"$(cat <<'EOF'\nIt's (ao spawn --name y)\nEOF\n)\"",
            "ao spawn --prompt \"$(cat <<EOF\nFix it\nEOF)\" --name x",
            "text=$( (cat <<EOF\ntext\nEOF) )\nao spawn --name x",
            "cat <(cat <<EOF\ntext\nEOF)\nao spawn --name x",
            "ao spawn --prompt \"$(cat <<'EOF'\n) EOF\nEOF\n)\" \\\n  --name x",
            "ao subagent list <<< it\\'s; ao spawn --name x",
            "echo $((1 << 2))\nao spawn --name x",
        )


class ScriptTests(Table):
    def test_found_in_text_that_a_shell_runs(self):
        self.found(
            "bash -c 'ao spawn --name x'",
            'sh -c "cd /srv && ao spawn --name x"',
            "bash -lc 'ao spawn --name x' name argument",
            "bash -euo pipefail -c 'ao spawn --name x'",
            "/bin/bash -o pipefail -c 'ao spawn --name x'",
            "timeout 60 bash -c 'ao spawn --name x' &",
            "bash -c $'cd /srv\\nao spawn --name x'",
            "bash -c \"bash -c 'ao spawn --name x'\"",
            "eval 'ao spawn --name x'",
            "eval ao spawn --name x",
            "bash <<'EOF'\nao spawn --name x\nEOF",
            "bash -s argument <<EOF\ncd /srv\nao spawn --name x\nEOF",
            "bash <<< 'ao spawn --name x'",
            "echo 'ao spawn --name x' | bash",
            "echo 'ao spawn --name x' 2>/dev/null | bash",
            "echo 'ao spawn --name x' 1>&1 | bash <&0",
            "bash 3<<'EOF' <&3\nao spawn --name x\nEOF",
            "bash 3<<< 'ao spawn --name x' <&3",
            "echo 'ao spawn --name x' | sudo bash -s",
            "cat <<'EOF' | sh\nao spawn --name x\nEOF",
            "cat <<'EOF' | tee start.sh | sh\nao spawn --name x\nEOF",
            "echo -e 'cd /srv\\nao spawn --name x' | bash",
            "printf 'ao spawn --name x\\n' | bash",
            "printf '%s\\n' 'cd /srv' 'ao spawn --name x' | bash",
            "bash -c \"$(cat <<'EOF'\nao spawn --name x\nEOF\n)\"",
            "eval \"$(echo 'ao spawn --name x')\"",
        )
        self.check(
            (
                'bash <<EOF\nao spawn --prompt "say \\"a --name b\\" now" --name x\nEOF',
                named("x"),
            ),
            ('ao spawn --name "$(echo x)"', named("x")),
            ("ao spawn --name $(echo x)", Start("worker", unreadable=("name",))),
            ('ao spawn --name "$(echo x 2>/dev/null)"', named("x")),
            ('ao spawn --name "$(echo x 12>/dev/null)"', named("x")),
            ('ao spawn --name "$(echo x >&1)"', named("x")),
            ('ao spawn --name "$(echo x >&2)"', Start("worker", unreadable=("name",))),
            ('ao spawn --name "$(echo x 1<>log)"', Start("worker", unreadable=("name",))),
            ('ao spawn --name "$(echo x > log)"', Start("worker", unreadable=("name",))),
            ('ao spawn --name "$( (echo a); echo x)"', Start("worker", unreadable=("name",))),
            ('bash -c "ao spawn --model $M"', Start("worker", unreadable=("model",))),
            ("bash -c 'ao spawn --model $1' _ m", Start("worker", unreadable=("model",))),
        )

    def test_not_found_in_text_that_no_shell_runs(self):
        self.not_found(
            "bash -c \"echo 'ao spawn'\"",
            'bash -c "$SCRIPT"',
            "bash run.sh 'ao spawn'",
            "bash run.sh <<< 'ao spawn'",
            "bash -c 'cat' <<< 'ao spawn'",
            "echo 'ao spawn' | tee log | wc -l",
            "echo 'ao spawn' > start.sh | bash",
            "echo 'ao spawn' | grep -c spawn && bash",
            "ssh demo bash <<'EOF'\nao spawn\nEOF",
            "eval \"$RUN\"",
        )


class RepeatTests(Table):
    """Whether a start may run more than once."""

    def test_a_start_in_a_loop(self):
        self.repeated(
            "for i in 1 2; do ao spawn --name x; done",
            "for i in 1 2; do ao spawn --name x & done; wait",
            "for ((i = 0; i < 1<<2; i++)); do ao spawn --name x; done",
            "while read -r line; do ao spawn --name x; done < list",
            "ls | while read -r line; do (ao spawn --name x); done",
            "until ao spawn --name x; do sleep 1; done",
            'until id="$(ao spawn --name x)"; do sleep 1; done',
            "until id=`ao spawn --name x`; do sleep 1; done",
            "select name in a b; do ao spawn --name x; done",
            "if ls; then for i in 1 2; do ao spawn --name x; done; fi",
            "for i in 1 2; do ((n += $(ao spawn --name x))); done",
            "for i in 1 2; do cat <<EOF; done\n$(ao spawn --name x)\nEOF",
        )
        self.check(
            (
                "for i in 1 2; do ao session fork p-1; done",
                Start("fork", session="p-1", repeats=True),
            ),
        )

    def test_a_loop_goes_on_after_what_it_holds(self):
        self.repeated(
            "for i in 1 2; do for j in 1 2; do ls; done; ao spawn --name x; done",
            "for i in 1 2; do { ls; }; ao spawn --name x; done",
            "for i in 1 2; do run() { ls; }; ao spawn --name x; done",
            "for i in 1 2; do case $i in done) ls ;; esac; ao spawn --name x; done",
            "for i in 1 2; do [[ $i =~ ^(done|idle)$ ]]; ao spawn --name x; done",
            "for i in 1 2; do states=(done idle); ao spawn --name x; done",
        )

    def test_a_start_next_to_a_loop(self):
        self.found(
            "ao spawn --name x; for i in 1 2; do ao session ls; done",
            "for i in 1 2; do ls; done; ao spawn --name x",
            "(until ls; do sleep 1; done) && ao spawn --name x",
            "while ls; do case $1 in done) break ;; esac; done; ao spawn --name x",
            "while read -r line; do echo $line; done < <(ao spawn --name x)",
            "[[ $1 =~ ^(for|while)$ ]] && ao spawn --name x",
            "words=(for while); ao spawn --name x",
            "echo for i in 1 2; ao spawn --name x",
        )

    def test_a_script_and_a_loop(self):
        self.repeated(
            "for i in 1 2; do bash -c 'ao spawn --name x'; done",
            "for i in 1 2; do eval 'ao spawn --name x'; done",
            "for i in 1 2; do bash <<'EOF'\nao spawn --name x\nEOF\ndone",
            "bash -c 'for i in 1 2; do ao spawn --name x; done'",
        )

    def test_a_function_that_runs_once(self):
        self.found(
            "run() { ao spawn --name x; }; run",
            "function run { ao spawn --name x; }\nrun a b > log",
            "run() { { ls; }; ao spawn --name x; }; if ls; then id=$(run); fi",
            "run() { bash -c 'ao spawn --name x'; }; run",
            "for i in 1 2; do run() { ao spawn --name x; }; done; run",
            "say() { echo $1; }; say a; ao spawn --name x; say b",
            "function say { echo $1; }; say a; ao spawn --name x; say b",
        )

    def test_a_function_that_may_run_more_than_once(self):
        self.repeated(
            "run() { ao spawn --name x; }; run; run",
            "function run { ao spawn --name x; }; run; run",
            "run() { { ls; }; ao spawn --name x; }; run; run",
            "run() (ao spawn --name x); run; run",
            "run() if ls; then ao spawn --name x; fi; run; run",
            "run() { ao spawn --name x; }; for i in 1 2; do run; done",
            "run() { for i in 1 2; do ao spawn --name x; done; }; run",
            "run() { ao spawn --name x || run; }; run",
            "run() { ao spawn --name x; }; again() { run; }; again; again",
            "run() { ao spawn --name x; }; run; eval 'run; run'",
            "run() { ao spawn --name x; }; trap run EXIT",
            "run() { ao spawn --name x; }; all=(run); ${all[0]}; ${all[0]}",
        )

    def test_a_program_that_may_run_it_more_than_once(self):
        self.repeated(
            "parallel ao spawn --name x ::: 1 2",
            "watch nice ao spawn --name x",
            "nice watch ao spawn --name x",
            "alias again='retry 3'; again ao spawn --name x",
        )


class BrokenTextTests(Table):
    def test_a_start_in_text_that_cannot_be_followed(self):
        unclear = unfollowed()
        self.check(
            ("ao spawn --name 'x", unclear),
            ('ao spawn --project p --prompt "Fix it', unclear),
            ("ao spawn --name a\nao spawn --name 'b", unclear),
            ("ao spawn --name $'x", unclear),
            ('ao spawn --name "$(cat name"', unclear),
            ("ao spawn --name `cat name", unclear),
            ("ao spawn --name ${name", unclear),
            ("(ao spawn", unclear),
            ("ls )\nao spawn", unclear),
            ("case $1 in go) ao spawn", unclear),
            ("~/bin/ao \\\n  spawn 'x", unclear),
            ("'ao' spawn 'x", unclear),
            ("ls 'x; ao status; ao ao spawn", unclear),
            ("ao session switch p-1 'codex", unfollowed("switch")),
            ("ao orchestrator spawn 'x", unfollowed("orchestrator")),
            ("ao call session.fork --input '{", unfollowed("fork")),
        )

    def test_a_start_before_the_place_that_cannot_be_followed(self):
        unclear = unfollowed(project="p")
        self.check(
            ("ao --project p spawn --model m\necho 'x", unclear),
            ("$AO spawn --project p; ao -p p spawn; ls )", unclear),
            ("start='ao spawn'\n$start --name x\necho 'x", unfollowed()),
            ("bash <<'EOF'\nao --project p spawn\necho 'x\nEOF", unclear),
            (
                "ao session --project p switch p-1 codex\necho 'x",
                unfollowed("switch", "p", "p-1"),
            ),
            (
                "ao session fork p-1; ao session fork p-2; ao session fork p-1; ls )",
                unfollowed("fork", session="p-1"),
                unfollowed("fork", session="p-2"),
                unfollowed("fork"),
            ),
            ("ao review trigger; ao spawn 'x", unfollowed("review"), unfollowed()),
        )

    def test_text_that_cannot_be_followed_and_names_no_start(self):
        self.not_found(
            "echo 'it",
            "ls )",
            "$(",
            "`",
            "${",
            '"\\',
            "ao status 'x",
            "ao spawn --help 'x",
            "ao task start 'x",
            "kakao spawn 'x",
            "ao-spawn 'x",
        )

    def test_a_broken_script_does_not_hide_the_starts_around_it(self):
        self.check(
            ("ao spawn --name x; bash -c 'ls )'", named("x")),
            (
                "bash -c 'ao session fork \"'; ao spawn --name x",
                unfollowed("fork"),
                named("x"),
            ),
        )

    def test_nesting_too_deep_to_follow(self):
        self.check(
            ("(" * 50_000,),
            ("$(" * 50_000 + "ao spawn", unfollowed()),
            ('"$(' * 50_000 + "ao spawn", unfollowed()),
            ("eval " * 500 + "ao spawn", unfollowed()),
            (
                "ao call session.spawn --input '" + '{"a":' * 50_000 + "'",
                Start("worker", unreadable=("command",)),
            ),
        )

    def test_a_null_character_is_dropped_as_the_shell_does(self):
        self.found("ao spa\0wn --name x")


class LongTextTests(Table):
    def test_long_chains_are_read_in_one_go(self):
        start = time.process_time()
        self.found(
            "env " * 100_000 + "ao spawn --name x",
            "! " * 200_000 + "ao spawn --name x",
            "{ " * 100_000 + "ao spawn --name x",
            "A=1 " * 100_000 + "ao spawn --name x",
            "a=ls; " + "$a " * 100_000 + "\nao spawn --name x",
            "a=1; " * 2_000 + "$a; " * 2_000 + "ao spawn --name x",
        )
        self.repeated(
            "$A " * 100_000 + "ao spawn --name x",
            "while " * 100_000 + "ao spawn --name x",
        )
        self.check(
            ("eval " * 50_000 + "ao spawn", unfollowed()),
            ("ao " + "$A " * 100_000 + "spawn", Start("worker", unreadable=("command",))),
        )
        self.assertLess(time.process_time() - start, 15)

    def test_a_start_behind_more_text_than_is_followed(self):
        self.check(
            (
                "a=ls; " + "$a; " * 20_000 + "start='ao spawn'; $start",
                unfollowed(),
            ),
            ("a=ls; " + "$a; " * 20_000,),
        )


class ToolTests(unittest.TestCase):
    def check(self, *rows):
        """Each row is a tool, its input, then the starts it must give."""
        for name, data, *starts in rows:
            with self.subTest(name, data=data):
                self.assertEqual(read_tool(name, data), starts)

    def test_tools_that_start_something(self):
        self.check(
            (
                "mcp__ao__session_spawn",
                {
                    "prompt": "Go",
                    "projectId": "p",
                    "harness": "codex",
                    "model": "gpt-6.3-astra",
                    "effort": "max",
                    "displayName": "Fix",
                },
                Start("worker", "p", "", "codex", "gpt-6.3-astra", "max", "", "Fix"),
            ),
            ("mcp__ao__session_spawn", {"prompt": "ao spawn"}, WORKER),
            ("mcp__ao__session_spawn", {"kind": "orchestrator"}, Start("orchestrator")),
            (
                "mcp__ao__session_switch",
                {"sessionId": "p-1", "harness": "codex", "effort": "low"},
                Start("switch", session="p-1", agent="codex", effort="low"),
            ),
            ("mcp__ao__session_fork", {"sessionId": "p-1"}, Start("fork", session="p-1")),
            (
                "mcp__ao__subagent_start",
                {"task": "Go", "title": "Look", "agent": "codex", "sessionId": "p-1"},
                Start("subagent", session="p-1", agent="codex", name="Look"),
            ),
            ("mcp__orchestrator__subagent_start", {"task": "Go"}, Start("subagent")),
            (
                "mcp__ao__automation_create",
                {"projectId": "p", "displayName": "Nightly", "kind": "worker", "model": "m"},
                Start("automation", project="p", model="m", name="Nightly"),
            ),
            (
                "mcp__ao__automation_update",
                {"automationId": "a-1", "harness": "codex"},
                Start("automation", agent="codex"),
            ),
            ("mcp__ao__review_trigger", {"sessionId": "p-1"}, Start("review", session="p-1")),
            ("mcp__ao__call", {"action": "session.spawn"}, WORKER),
            (
                "mcp__ao__call",
                {"action": "session.switch-agent", "input": {"sessionId": "p-1", "model": "opus"}},
                Start("switch", session="p-1", model="opus"),
            ),
        )

    def test_tools_that_start_nothing(self):
        self.check(
            ("mcp__ao__session_list", {}),
            ("mcp__ao__session_restore", {"sessionId": "p-1"}),
            ("mcp__ao__automation_update", {"automationId": "a-1", "enabled": False}),
            ("mcp__ao__automation_list", {"projectId": "p"}),
            ("mcp__ao__session_send", {"sessionId": "p-1", "message": "ao spawn"}),
            ("mcp__ao__call", {}),
            ("mcp__ao__call", None),
            ("mcp__ao__session_list", None),
            ("mcp__ao__call", {"action": "session.list", "input": {"projectId": "p"}}),
            ("mcp__ao__call", {"action": ["session.spawn"]}),
            ("mcp__ao__call", {"action": "project.configure", "input": {"id": "p"}}),
            ("mcp__ao__call", {"action": "project.update"}),
            ("mcp__demo__session_spawn", {"prompt": "Go"}),
            ("session_spawn", {"prompt": "Go"}),
            ("Bash", {"command": "ao spawn"}),
        )

    def test_values_are_taken_as_they_are(self):
        self.check(
            ("mcp__ao__session_spawn", {"model": "$M"}, Start("worker", model="$M")),
            ("mcp__ao__session_spawn", {"model": None, "effort": ""}, WORKER),
            ("mcp__ao__session_spawn", {"model": 5}, Start("worker", unreadable=("model",))),
            ("mcp__ao__session_spawn", None, Start("worker", unreadable=("command",))),
            (
                "mcp__ao__call",
                {"action": "session.spawn", "input": '{"model": "opus"}'},
                Start("worker", unreadable=("command",)),
            ),
        )
