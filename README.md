# SMC Strategy

Independent development of a Smart Money Concepts (SMC) analysis and signal-generation strategy.

## Project goals

- Develop an independent SMC analysis engine.
- Detect market structure, liquidity sweeps, displacement, Fair Value Gaps (FVG), and Order Blocks (OB).
- Generate CALL and PUT signals based on confirmed market conditions.
- Support M1 and M5 timeframes.
- Test strategy logic independently before integration into the main bot.

## Project structure

- research/smc/ - SMC analysis engine.
- tests/smc/ - automated tests.
- schema*.sql - database schema versions and protection rules.

## Development status

- Analyzer v1.1 - baseline implementation.
- Analyzer v1.2 - active development.
- Integration and comprehensive testing are pending.

## Important

This project is for market analysis, research, and signal generation only. It does not execute trades.
