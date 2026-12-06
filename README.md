# Auralis — Multimodal Wearable Physiological Monitoring System

Auralis is a research-oriented wearable technology project exploring the integration of physiological sensors, embedded systems, and edge artificial intelligence to identify patterns associated with physiological stress.

The project aims to develop an affordable, modular platform that combines multiple physiological signals with contextual information to support research into physiological arousal and stress-related patterns.

> **Research disclaimer:** Auralis is a prototype under development. It is not a clinically validated diagnostic device and must not be used to diagnose panic attacks, anxiety disorders, or other medical conditions.

## Project Objectives

- Develop a wearable platform for multimodal physiological data acquisition.
- Integrate physiological sensors with an ESP32-based embedded system.
- Explore preprocessing and feature extraction for physiological signals.
- Investigate machine-learning methods for classifying stress-related patterns.
- Explore edge inference and efficient data processing.
- Develop supporting software for displaying and analyzing acquired signals.
- Evaluate sensor performance and system reliability through appropriate testing.

## System Components

The following are planned or candidate components and may change during development:

- **PPG:** MAX30100 on the breadboard and perfboard prototypes; MAX30102 planned for the custom PCB (a sensor change requires renewed validation).
- **Electrodermal activity:** ADS1115-based EDA front end (330 kOhm divider, conductance in µS), replacing the earlier GSR module.
- **Temperature:** 10 kOhm NTC thermistor read by the ADS1115 (calibration against a reference thermometer pending).
- **Motion:** MPU6500 accelerometer and gyroscope (on a GY-521 board sold as MPU6050) for activity context.
- **Embedded platform:** Seeed Studio XIAO ESP32-C3 on the perfboard prototype (a generic ESP32 DevKit on the earlier
  breadboard) for sensor interfacing, data acquisition and edge inference.
- **Machine learning:** Python-based preprocessing, feature extraction, and model development.
- **Software interface:** A dashboard or application for displaying and analyzing data.

## Machine-Learning Approach

Initial development will investigate public physiological datasets, including WESAD, using the labels actually provided by the dataset.

Potential approaches include:
- Feature-based classification using models such as Random Forest and XGBoost.
- Signal preprocessing and feature extraction.
- Activity-aware interpretation of physiological changes.
- Exploration of lightweight models suitable for embedded deployment.

WESAD provides stress-related experimental labels rather than clinical panic-attack diagnoses. Any clinical anxiety-related claims would require appropriately labelled data, ethics approval, and independent validation.

## Repository Structure

- `hardware/` — CAD, PCB, sensor integration, FEA, and bill of materials.
- `firmware/` — ESP32 firmware and sensor interfacing.
- `software/` — Data processing, machine learning, backend, dashboard, and application code.
- `research/` — Literature review, methodology, references, and approved research materials.
- `testing/` — Hardware, software, and validation tests.
- `documentation/` — Architecture, setup instructions, and progress reports.
- `competitions/` — Competition-specific deliverables and supporting evidence.
- `assets/` — Project diagrams and non-confidential images.

## Development Status

Current status, separating planned, host-verified and physically validated functionality:
[implementation status](documentation/system-architecture/implementation-status.md). Nothing is physically
validated yet. Setup and tests: [development setup](documentation/setup-guides/development-setup.md).
XIAO ESP32-C3 / ESP32 builds, on-device verification and benchmarking:
[deployment and validation](documentation/system-architecture/esp32-deployment-and-validation.md); device test steps
for the hardware team: [hardware validation guide](documentation/setup-guides/esp32-hardware-validation-guide.md).

Auralis is under active development. Hardware integration, detailed mechanical design, PCB development, machine-learning workflows, and study documentation may be at different stages of completion.

Only verified implementation results and completed tests will be reported as finished. Planned features and preliminary analyses will be clearly identified as such.

## Research Ethics and Data Protection

Human-participant studies will only proceed after obtaining the necessary institutional ethical approval and following the approved protocol.

Personal or identifiable participant data, confidential clinical information, credentials, and private institutional documents must not be stored in this public-facing project documentation.

## Project Applications

This repository supports the development lifecycle of Auralis, including engineering development, research documentation, prototype testing, and relevant innovation or competition submissions.

## Contributions

Team members should use meaningful commit messages, document major design changes, and preserve relevant native engineering files and test evidence.

## Disclaimer

This project is intended for research and engineering development. Its outputs are experimental and are not a substitute for professional medical assessment or diagnosis.
