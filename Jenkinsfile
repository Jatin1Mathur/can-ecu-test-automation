// Jenkins declarative pipeline: lint -> unit tests -> SiL tests -> (optional) HiL tests -> reports.
// Runs on Windows or Linux agents. HiL runs only on an agent labelled 'hil-bench'
// that has the ESP32 ECU and a USB-CAN adapter connected.

pipeline {
    agent { label params.AGENT_LABEL }

    parameters {
        string(name: 'AGENT_LABEL', defaultValue: 'windows', description: 'Agent for lint, unit and SiL tests')
        booleanParam(name: 'RUN_HIL', defaultValue: false, description: 'Also run the suite against the real ECU')
        string(name: 'HIL_PORT', defaultValue: 'COM5', description: 'USB-CAN adapter port on the HiL bench')
        string(name: 'PYTEST_ARGS', defaultValue: '', description: 'Extra pytest arguments, e.g. -m smoke')
    }

    triggers {
        cron('H 2 * * *')        // nightly full regression
        pollSCM('H/15 * * * *')  // or replace with a webhook
    }

    options {
        timestamps()
        timeout(time: 30, unit: 'MINUTES')
        buildDiscarder(logRotator(numToKeepStr: '30'))
    }

    stages {
        stage('Setup') {
            steps {
                script {
                    if (isUnix()) {
                        sh 'python3 -m venv .venv && .venv/bin/python -m pip install -q -e ".[dev,hil]"'
                    } else {
                        bat 'py -3 -m venv .venv && .venv\\Scripts\\python -m pip install -q -e ".[dev,hil]"'
                    }
                }
            }
        }

        stage('Lint') {
            steps { script { run('python -m ruff check .') } }
        }

        stage('Unit tests') {
            steps { script { run('python -m pytest tests/unit --junitxml=reports/junit-unit.xml') } }
        }

        stage('SiL tests') {
            steps {
                script {
                    // results.db, traces and Allure results are written by the pytest plugin
                    run("python -m pytest tests/test_specs.py ${params.PYTEST_ARGS} --junitxml=reports/junit-sil.xml --alluredir=reports/allure-results")
                }
            }
        }

        stage('HiL tests') {
            when { expression { params.RUN_HIL } }
            agent { label 'hil-bench' }
            steps {
                bat ".\\scripts\\run_tests.bat hil ${params.HIL_PORT} tests/test_specs.py ${params.PYTEST_ARGS}"
            }
            post {
                always {
                    junit allowEmptyResults: true, testResults: 'reports/junit.xml'
                    archiveArtifacts allowEmptyArchive: true, artifacts: 'reports/**'
                }
            }
        }
    }

    post {
        always {
            script { run('python -m testbench.report --no-gate') }
            junit allowEmptyResults: true, testResults: 'reports/junit-*.xml'
            archiveArtifacts allowEmptyArchive: true, artifacts: 'reports/**'
            // Needs the "Allure Jenkins" and "HTML Publisher" plugins; remove these two lines if not installed.
            allure includeProperties: false, results: [[path: 'reports/allure-results']]
            publishHTML(target: [reportDir: 'reports', reportFiles: 'traceability.html',
                                 reportName: 'Requirement Traceability', keepAll: true, alwaysLinkToLastBuild: true])
        }
    }
}

// Runs a command inside the virtual environment on Windows and Linux agents.
def run(String cmd) {
    if (isUnix()) {
        sh ". .venv/bin/activate && ${cmd}"
    } else {
        bat "call .venv\\Scripts\\activate.bat && ${cmd}"
    }
}
