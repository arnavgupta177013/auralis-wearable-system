import { StrictMode, Suspense, lazy } from "react";
import { createRoot } from "react-dom/client";
import { HashRouter, Navigate, Route, Routes } from "react-router-dom";
import "./index.css";
import { AppProvider, useApp } from "./state/context";
import { createMockSource } from "./data/mock/mockSource";
import { createHttpSource } from "./data/http";
import { API_BASE, DEMO } from "./app/dataMode";
import { Shell } from "./app/Shell";
import { Landing } from "./features/landing/Landing";
import { SignIn } from "./features/auth/SignIn";
import { Overview } from "./features/overview/Overview";
import { PatientHome } from "./features/patient/Home";
import { REVIEW } from "./app/scope";
import { DoctorSignIn } from "./features/auth/DoctorSignIn";

const Live = lazy(() => import("./features/live/Live").then((m) => ({ default: m.Live })));
const Device = lazy(() => import("./features/device/Device").then((m) => ({ default: m.Device })));
const Calibration = lazy(() => import("./features/calibration/Calibration").then((m) => ({ default: m.Calibration })));
const Alerts = lazy(() => import("./features/alerts/Alerts").then((m) => ({ default: m.Alerts })));
const Sessions = lazy(() => import("./features/sessions/Sessions").then((m) => ({ default: m.Sessions })));
const SessionDetail = lazy(() => import("./features/sessions/SessionDetail").then((m) => ({ default: m.SessionDetail })));
const Research = lazy(() => import("./features/research/Research").then((m) => ({ default: m.Research })));
const Settings = lazy(() => import("./features/settings/Settings").then((m) => ({ default: m.Settings })));
const Trends = lazy(() => import("./features/patient/Trends").then((m) => ({ default: m.Trends })));
const CheckIns = lazy(() => import("./features/patient/CheckIns").then((m) => ({ default: m.CheckIns })));
const ClinicOverview = lazy(() => import("./features/clinic/Overview").then((m) => ({ default: m.ClinicOverview })));
const PatientList = lazy(() => import("./features/clinic/Patients").then((m) => ({ default: m.PatientList })));
const PatientProfile = lazy(() => import("./features/clinic/Profile").then((m) => ({ default: m.PatientProfile })));
const AlertsInbox = lazy(() => import("./features/clinic/AlertsInbox").then((m) => ({ default: m.AlertsInbox })));
const ClinicReports = lazy(() => import("./features/clinic/Reports").then((m) => ({ default: m.ClinicReports })));
const LiveDashboard = lazy(() => import("./features/live/LiveDashboard").then((m) => ({ default: m.LiveDashboard })));
const Recording = lazy(() => import("./features/sessions/Recording").then((m) => ({ default: m.Recording })));
const Consent = lazy(() => import("./features/consent/Consent").then((m) => ({ default: m.Consent })));
const GatewayHome = lazy(() => import("./features/patient/GatewayHome").then((m) => ({ default: m.GatewayHome })));
const GatewayTrends = lazy(() => import("./features/patient/GatewayTrends").then((m) => ({ default: m.GatewayTrends })));
const GatewayCheckIns = lazy(() => import("./features/patient/GatewayCheckIns").then((m) => ({ default: m.GatewayCheckIns })));

// The data source is decided once per page load (src/app/dataMode.ts): the gateway, or the demonstration the user
// chose explicitly. Backend mode never falls back to simulated data.
const { source, demo } = DEMO ? createMockSource(1, "typical_session") : { source: createHttpSource({ baseUrl: API_BASE }), demo: null };

function RequireSession({ children, role }: { children: React.ReactNode; role: "patient" | "clinician" }) {
  const { session, restoring } = useApp();
  if (restoring) return <Loading />;
  if (!session) return <Navigate to={`/sign-in?next=${encodeURIComponent(location.hash.slice(1) || (role === "clinician" ? "/clinic" : "/app"))}&role=${role}`} replace />;
  if (session.role !== role) return <Navigate to={session.role === "clinician" ? "/clinic" : "/app"} replace />;
  return <>{children}</>;
}

const S = (el: React.ReactNode) => <Suspense fallback={<Loading />}>{el}</Suspense>;

function Loading() {
  return <div className="h-40" aria-busy="true" aria-label="Loading" />;
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <AppProvider source={source} demo={demo}>
      <HashRouter>
        {REVIEW ? (
        <Routes>
          <Route path="/" element={<Navigate to="/sign-in" replace />} />
          <Route path="/sign-in" element={<SignIn />} />
          <Route
            path="/app"
            element={
              <RequireSession role="patient">
                <Shell variant="patient" />
              </RequireSession>
            }
          >
            <Route index element={<Navigate to="/app/live" replace />} />
            <Route path="live" element={S(<LiveDashboard />)} />
            <Route path="device" element={S(<Device />)} />
            <Route path="recording" element={S(<Recording />)} />
            <Route path="consent" element={S(<Consent />)} />
            <Route path="*" element={<Navigate to="/app/live" replace />} />
          </Route>
          <Route path="*" element={<Navigate to="/sign-in" replace />} />
        </Routes>
        ) : (
        <Routes>
          <Route path="/" element={<Landing />} />
          <Route path="/sign-in" element={<SignIn />} />
          <Route
            path="/app"
            element={
              <RequireSession role="patient">
                <Shell variant="patient" />
              </RequireSession>
            }
          >
            <Route index element={DEMO ? <PatientHome /> : S(<GatewayHome />)} />
            <Route path="now" element={<Overview />} />
            <Route path="trends" element={DEMO ? S(<Trends />) : S(<GatewayTrends />)} />
            <Route path="checkins" element={DEMO ? S(<CheckIns />) : S(<GatewayCheckIns />)} />
            <Route path="live" element={S(<Live />)} />
            <Route path="dashboard" element={S(<LiveDashboard />)} />
            <Route path="recording" element={S(<Recording />)} />
            <Route path="consent" element={S(<Consent />)} />
            <Route path="device" element={S(<Device />)} />
            <Route path="calibration" element={S(<Calibration />)} />
            <Route path="alerts" element={S(<Alerts />)} />
            <Route path="sessions" element={S(<Sessions />)} />
            <Route path="sessions/:id" element={S(<SessionDetail />)} />
            <Route path="research" element={S(<Research />)} />
            <Route path="settings" element={S(<Settings />)} />
          </Route>
          {DEMO ? (
          <Route
            path="/clinic"
            element={
              <RequireSession role="clinician">
                <Shell variant="clinician" />
              </RequireSession>
            }
          >
            <Route index element={S(<ClinicOverview />)} />
            <Route path="patients" element={S(<PatientList />)} />
            <Route path="patients/:id" element={S(<PatientProfile />)} />
            <Route path="alerts" element={S(<AlertsInbox />)} />
            <Route path="reports" element={S(<ClinicReports />)} />
            <Route path="research" element={S(<Research />)} />
            <Route path="settings" element={S(<Settings />)} />
          </Route>
          ) : (
          // The gateway has no clinician role, account or patient association (ADR-B11: one local identity), so in
          // backend mode every doctor-portal address opens the doctor sign-in, which grants nothing by itself.
          <Route path="/clinic/*" element={<DoctorSignIn />} />
          )}
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
        )}
      </HashRouter>
    </AppProvider>
  </StrictMode>,
);
