# Delta for demo-api

## Purpose

Expose stored data, nowcasts, errors, savings and monitoring information through a read-only HTTP API served locally.

## ADDED Requirements

### Requirement: Read-only and versioned
The API SHALL expose only GET endpoints under `/api/v1` and MUST open the store read-only; it SHALL provide an OpenAPI description.

#### Scenario: Write attempt
- **WHEN** a client sends POST, PUT, PATCH or DELETE to any `/api/v1` path
- **THEN** the response is 405 and nothing in the store changes

### Requirement: Forecast endpoints
The API SHALL return forecasts as of a requested time (`as_of`, default now) with quantiles, issue time and the replay flag, for a time window and lead range.

#### Scenario: As-of query
- **WHEN** a client asks for forecasts as of a past time
- **THEN** only rows with `issued_at_utc` at or before that time are used, and the newest per target interval is returned

### Requirement: Comparison and savings endpoints
The API SHALL return forecast versus actual production, error by lead, and the settlement summary (volume, cost, saving versus the baseline) for a period, variants and spread, and MUST state when day-ahead prices are missing instead of returning zeros.

#### Scenario: Prices missing
- **WHEN** no day-ahead price is stored for the requested period
- **THEN** the savings response contains an explicit `missing_inputs` entry naming the series

### Requirement: Local service and attribution
The API SHALL bind to 127.0.0.1 by default, require no authentication, and MUST attach the attribution of every source used to the responses that contain source data.

#### Scenario: Default binding
- **WHEN** the service starts without a host option
- **THEN** it accepts connections only on the loopback interface

#### Scenario: Attribution
- **WHEN** a response contains Fingrid, ECMWF or EUMETSAT data
- **THEN** it lists the source, its licence and the attribution text

### Requirement: No secrets in output
Responses, logs and error messages MUST NOT contain credentials or tokens read from the environment.

#### Scenario: Error path
- **WHEN** a request makes the application fail
- **THEN** the response contains a generic error and a request identifier, and no environment value
