import 'package:flutter/material.dart';
import 'package:flutter_bloc/flutter_bloc.dart';
import 'package:provider/provider.dart';
import 'package:rayye/helpers/loading/loading_screen.dart';
import 'package:rayye/l10n/app_localizations.dart';
import 'package:rayye/services/auth/bloc/auth_bloc.dart';
import 'package:rayye/services/auth/bloc/auth_event.dart';
import 'package:rayye/services/auth/bloc/auth_state.dart';
import 'package:rayye/services/auth/firebase_auth_provider.dart';
import 'package:rayye/services/irrigation/irrigation_service.dart';
import 'package:rayye/services/irrigation/irrigation_backend.dart';
import 'package:rayye/views/forgot_password_view.dart';
import 'package:rayye/views/login_view.dart';
import 'package:rayye/views/register_view.dart';
import 'package:rayye/screens/app_shell.dart';
import 'package:rayye/theme/app_theme.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  runApp(
    // Simulated by default; `--dart-define=RAYYE_BACKEND=api` selects the
    // cloud API (see irrigation_backend.dart for base URL / tunnel usage).
    ChangeNotifierProvider<IrrigationService>(
      create: (_) => IrrigationBackend.create(),
      child: MaterialApp(
        supportedLocales: AppLocalizations.supportedLocales,
        localizationsDelegates: AppLocalizations.localizationsDelegates,
        title: 'Rayye Smart Irrigation',
        debugShowCheckedModeBanner: false,
        theme: AppTheme.theme,
        home: BlocProvider<AuthBloc>(
          create: (context) => AuthBloc(FirebaseAuthProvider()),
          child: const HomePage(),
        ),
      ),
    ),
  );
}

class HomePage extends StatefulWidget {
  const HomePage({Key? key}) : super(key: key);

  @override
  State<HomePage> createState() => _HomePageState();
}

class _HomePageState extends State<HomePage> {
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      context.read<AuthBloc>().add(const AuthEventInitialize());
    });
  }

  @override
  Widget build(BuildContext context) {
    return BlocConsumer<AuthBloc, AuthState>(
      listener: (context, state) {
        if (state.isLoading) {
          LoadingScreen().show(
            context: context,
            text: state.loadingText ?? 'Please wait a moment',
          );
        } else {
          LoadingScreen().hide();
        }
      },
      builder: (context, state) {
        if (state is AuthStateLoggedIn) {
          return const AppShell();
        } else if (state is AuthStateNeedsVerification) {
          return const AppShell();
        } else if (state is AuthStateLoggedOut) {
          return const LoginView();
        } else if (state is AuthStateForgotPassword) {
          return const ForgotPasswordView();
        } else if (state is AuthStateRegistering) {
          return const RegisterView();
        } else {
          return const Scaffold(
            body: Center(child: CircularProgressIndicator()),
          );
        }
      },
    );
  }
}
