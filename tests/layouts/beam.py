"""Kinds of BEAM project, for tests that run a check in every layout."""

from __future__ import annotations

from tests.layouts.model import NOTHING_DECLARED, UNMANAGED, ProjectLayout

LAYOUTS = (
    ProjectLayout(
        name="Mix Elixir",
        files={
            "mix.exs": "defmodule Shop.MixProject do\n  use Mix.Project\nend\n",
            "lib/shop.ex": "defmodule Shop do\nend\n",
        },
        languages=frozenset({"Elixir"}),
        build_systems=frozenset({"Mix"}),
        skipped=NOTHING_DECLARED,
    ),
    ProjectLayout(
        name="rebar3 Erlang",
        skipped=UNMANAGED,
        files={"rebar.config": "{erl_opts, [debug_info]}.\n", "src/shop.erl": "-module(shop).\n"},
        languages=frozenset({"Erlang"}),
        build_systems=frozenset({"rebar3"}),
    ),
)
