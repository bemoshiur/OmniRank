---
title: "Rust ownership explained"
description: "What ownership, borrowing and lifetimes mean, with small examples."
slug: rust-ownership-explained
date: 2026-01-20
author: Jane Roe
tags: [rust, memory]
related: [no-such-post]
language: en
---

# Rust ownership explained

Every value in Rust has one owner. This is the second article in the series that starts with [Getting started with Rust](getting-started-with-rust.md), so install the toolchain first.

## Borrowing

A reference borrows a value without taking ownership.

![Diagram of a borrow](/images/rust-ownership-diagram.png)
