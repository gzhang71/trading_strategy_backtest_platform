from datetime import datetime
from sqlalchemy import (
    Column, Integer, String, Float, DateTime, Date,
    ForeignKey, UniqueConstraint, Index,
)
from sqlalchemy.orm import relationship
from database.connection import Base


class Ticker(Base):
    __tablename__ = "tickers"

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String(20), unique=True, nullable=False, index=True)
    name = Column(String(255))
    asset_type = Column(String(10), default="stock")
    created_at = Column(DateTime, default=datetime.utcnow)

    stock_prices = relationship("StockPrice", back_populates="ticker", cascade="all, delete-orphan")
    option_contracts = relationship("OptionContract", back_populates="underlying_ticker", cascade="all, delete-orphan")


class StockPrice(Base):
    __tablename__ = "stock_prices"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ticker_id = Column(Integer, ForeignKey("tickers.id"), nullable=False)
    timestamp = Column(DateTime, nullable=False)
    timespan = Column(String(10), nullable=False, default="hour")
    open = Column(Float)
    high = Column(Float)
    low = Column(Float)
    close = Column(Float)
    volume = Column(Float)
    vwap = Column(Float)
    created_at = Column(DateTime, default=datetime.utcnow)

    ticker = relationship("Ticker", back_populates="stock_prices")

    __table_args__ = (
        UniqueConstraint("ticker_id", "timestamp", "timespan", name="uq_stock_price"),
        Index("ix_stock_prices_ticker_ts", "ticker_id", "timestamp"),
    )


class OptionContract(Base):
    __tablename__ = "option_contracts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ticker_id = Column(Integer, ForeignKey("tickers.id"), nullable=False)
    option_ticker = Column(String(40), unique=True, nullable=False, index=True)
    strike_price = Column(Float, nullable=False)
    expiration_date = Column(Date, nullable=False)
    option_type = Column(String(4), nullable=False)  # 'call' or 'put'
    shares_per_contract = Column(Integer, default=100)
    created_at = Column(DateTime, default=datetime.utcnow)

    underlying_ticker = relationship("Ticker", back_populates="option_contracts")
    prices = relationship("OptionPrice", back_populates="contract", cascade="all, delete-orphan")

    __table_args__ = (
        Index("ix_option_contracts_ticker_expiry", "ticker_id", "expiration_date"),
    )


class OptionPrice(Base):
    __tablename__ = "option_prices"

    id = Column(Integer, primary_key=True, autoincrement=True)
    contract_id = Column(Integer, ForeignKey("option_contracts.id"), nullable=False)
    timestamp = Column(DateTime, nullable=False)
    open = Column(Float)
    high = Column(Float)
    low = Column(Float)
    close = Column(Float)
    volume = Column(Float)
    open_interest = Column(Float)
    implied_volatility = Column(Float)
    delta = Column(Float)
    gamma = Column(Float)
    theta = Column(Float)
    vega = Column(Float)
    created_at = Column(DateTime, default=datetime.utcnow)

    contract = relationship("OptionContract", back_populates="prices")

    __table_args__ = (
        UniqueConstraint("contract_id", "timestamp", name="uq_option_price"),
        Index("ix_option_prices_contract_ts", "contract_id", "timestamp"),
    )
